const state = {
  params: [],
  presets: [],
  selectedPresetId: "",
  settings: {},
};

const $ = (id) => document.getElementById(id);

function setMessage(text, isError = false) {
  const message = $("message");
  message.textContent = text;
  message.classList.toggle("error", isError);
}

async function api(path, options = {}) {
  const isForm = options.body instanceof FormData;
  const response = await fetch(path, {
    ...options,
    headers: isForm
      ? options.headers || {}
      : {
          "Content-Type": "application/json",
          ...(options.headers || {}),
        },
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : {};
  if (!response.ok) {
    throw new Error(data.error || `HTTP ${response.status}`);
  }
  return data;
}

function currentWorkflowId() {
  return $("workflowId").value.trim();
}

function currentApiKey() {
  return $("apiKey").value.trim();
}

function stringifyValue(value) {
  if (value === null || typeof value === "object") {
    return JSON.stringify(value, null, 2);
  }
  return String(value);
}

function formatDateTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = (number) => String(number).padStart(2, "0");
  return [
    date.getFullYear(),
    "-",
    pad(date.getMonth() + 1),
    "-",
    pad(date.getDate()),
    " ",
    pad(date.getHours()),
    ":",
    pad(date.getMinutes()),
    ":",
    pad(date.getSeconds()),
  ].join("");
}

function parseValue(text, valueType) {
  const trimmed = text.trim();
  if (valueType === "integer") {
    const value = Number(trimmed);
    if (!Number.isInteger(value)) throw new Error(`整数解析失败: ${text}`);
    return value;
  }
  if (valueType === "number") {
    const value = Number(trimmed);
    if (!Number.isFinite(value)) throw new Error(`数字解析失败: ${text}`);
    return value;
  }
  if (valueType === "boolean") {
    if (trimmed === "true") return true;
    if (trimmed === "false") return false;
    throw new Error(`布尔值只能是 true 或 false: ${text}`);
  }
  if (valueType === "null") {
    return trimmed ? JSON.parse(trimmed) : null;
  }
  if (valueType === "array" || valueType === "object") {
    return JSON.parse(trimmed);
  }
  return text;
}

function renderParams() {
  const body = $("paramsBody");
  body.innerHTML = "";
  for (const [index, param] of state.params.entries()) {
    const row = document.createElement("tr");
    const isImage = isImageUploadParam(param);
    const control = isImage
      ? `
        <div class="image-control">
          <textarea class="param-value" data-index="${index}" spellcheck="false"></textarea>
          <div class="image-actions">
            <label class="file-button">
              选择图片
              <input class="image-file" data-index="${index}" type="file" accept="image/*" />
            </label>
            <span class="selected-file" data-file-label="${index}">未选择新图片</span>
          </div>
          <input class="image-path" data-index="${index}" placeholder="本地图片绝对路径；浏览器无法读取原路径时可手动粘贴" />
          <div class="hint">提交时会优先上传选择的图片；如果只填写绝对路径，则服务端读取该路径上传。上方值是当前 RunningHub image fileName。</div>
        </div>
      `
      : `<textarea class="param-value" data-index="${index}" spellcheck="false"></textarea>`;
    row.innerHTML = `
      <td class="mono">${escapeHtml(param.nodeId)}</td>
      <td>${escapeHtml(param.classType || "")}</td>
      <td class="mono">${escapeHtml(param.fieldName)}</td>
      <td>${control}</td>
      <td><button class="danger small delete-param" data-index="${index}" type="button">删除字段</button></td>
    `;
    const textarea = row.querySelector(".param-value");
    textarea.value = stringifyValue(param.fieldValue);
    if (isImage) {
      row.querySelector(".image-path").value = param.localImagePath || "";
    }
    body.appendChild(row);
  }
  $("paramCount").textContent = `${state.params.length} 项`;
}

function deleteParam(index) {
  const removed = state.params[index];
  if (!removed) return;
  state.params.splice(index, 1);
  renderParams();
  setMessage(`已从当前参数中删除 node ${removed.nodeId} / ${removed.fieldName}。重新获取工作流参数可恢复。`);
}

function isImageUploadParam(param) {
  const classType = String(param.classType || "").toLowerCase();
  const fieldName = String(param.fieldName || "").toLowerCase();
  return param.inputKind === "image_upload" || (fieldName === "image" && classType.includes("loadimage") && !classType.includes("url"));
}

function collectParams({ includeFiles = false } = {}) {
  const nextParams = state.params.map((param) => ({ ...param }));
  const files = [];
  document.querySelectorAll("#paramsBody .param-value").forEach((textarea) => {
    const index = Number(textarea.dataset.index);
    const param = nextParams[index];
    param.fieldValue = parseValue(textarea.value, param.valueType || inferValueType(param.fieldValue));
    if (isImageUploadParam(param)) {
      param.inputKind = "image_upload";
    }
  });
  document.querySelectorAll("#paramsBody .image-path").forEach((input) => {
    const index = Number(input.dataset.index);
    const param = nextParams[index];
    param.localImagePath = input.value.trim();
  });
  if (includeFiles) {
    document.querySelectorAll("#paramsBody .image-file").forEach((input) => {
      const index = Number(input.dataset.index);
      const file = input.files && input.files[0];
      if (!file) return;
      const param = nextParams[index];
      const uploadField = `upload_${index}`;
      param.localUploadField = uploadField;
      param.localOriginalName = file.name;
      if (file.path && !param.localImagePath) {
        param.localImagePath = file.path;
      }
      files.push({ field: uploadField, file });
    });
  }
  state.params = nextParams;
  return { params: nextParams, files };
}

function inferValueType(value) {
  if (Array.isArray(value)) return "array";
  if (value === null) return "null";
  return typeof value;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

async function loadWorkflowParams() {
  const workflowId = currentWorkflowId();
  if (!workflowId) {
    setMessage("请先填写 Workflow ID。", true);
    return;
  }
  setMessage("正在从 RunningHub 获取工作流 JSON...");
  try {
    const data = await api("/api/workflow/params", {
      method: "POST",
      body: JSON.stringify({ apiKey: currentApiKey(), workflowId }),
    });
    state.params = data.params || [];
    renderParams();
    setMessage(`已加载 ${state.params.length} 个可填写字段，跳过 ${data.skippedLinkFields || 0} 个节点连接字段。`);
  } catch (error) {
    setMessage(error.message, true);
  }
}

async function refreshPresets() {
  try {
    const data = await api("/api/presets");
    state.presets = data.presets || [];
    const select = $("presetSelect");
    select.innerHTML = '<option value="">选择已保存参数</option>';
    for (const preset of state.presets) {
      const option = document.createElement("option");
      option.value = preset.id;
      option.textContent = `${preset.name} (${preset.workflowId})`;
      select.appendChild(option);
    }
    select.value = state.selectedPresetId;
  } catch (error) {
    setMessage(error.message, true);
  }
}

function renderSettings(settings) {
  state.settings = settings || {};
  $("configDownloadsDir").value = state.settings.downloadsDir || "";
  $("configUploadsDir").value = state.settings.uploadsDir || "";
  $("configPollInterval").value = state.settings.pollIntervalSeconds || 5;
  $("configMaxConcurrent").value = state.settings.maxConcurrentTasks || 3;
  $("configDataDir").value = state.settings.dataDir || "";
  $("configDbPath").value = state.settings.dbPath || "";
  $("configUpdatedAt").textContent = state.settings.updatedAt ? `最后更新 ${formatDateTime(state.settings.updatedAt)}` : "";
}

async function loadSettings() {
  try {
    const data = await api("/api/settings");
    renderSettings(data.settings || {});
  } catch (error) {
    setMessage(error.message, true);
  }
}

async function saveSettings() {
  try {
    const data = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        downloadsDir: $("configDownloadsDir").value.trim(),
        uploadsDir: $("configUploadsDir").value.trim(),
        pollIntervalSeconds: Number($("configPollInterval").value),
        maxConcurrentTasks: Number($("configMaxConcurrent").value),
      }),
    });
    renderSettings(data.settings || {});
    setMessage("配置已保存，新的下载目录和运行参数已立即生效。");
    await refreshJobs();
  } catch (error) {
    setMessage(error.message, true);
  }
}

async function savePreset() {
  const workflowId = currentWorkflowId();
  if (!workflowId) {
    setMessage("请先填写 Workflow ID。", true);
    return;
  }
  try {
    const { params } = collectParams();
    const data = await api("/api/presets", {
      method: "POST",
      body: JSON.stringify({
        name: $("presetName").value.trim(),
        workflowId,
        params,
      }),
    });
    state.selectedPresetId = data.preset.id;
    await refreshPresets();
    setMessage(`已保存参数: ${data.preset.name}`);
  } catch (error) {
    setMessage(error.message, true);
  }
}

function loadSelectedPreset() {
  const presetId = $("presetSelect").value;
  state.selectedPresetId = presetId;
  const preset = state.presets.find((item) => item.id === presetId);
  if (!preset) return;
  $("workflowId").value = preset.workflowId;
  $("presetName").value = preset.name;
  state.params = (preset.params || preset.nodeInfoList || []).map((item) => ({
    ...item,
    classType: item.classType || "",
    valueType: item.valueType || inferValueType(item.fieldValue),
  }));
  renderParams();
  setMessage(`已加载保存参数: ${preset.name}`);
}

async function deleteSelectedPreset() {
  const presetId = $("presetSelect").value;
  if (!presetId) return;
  try {
    await api(`/api/presets/${encodeURIComponent(presetId)}`, { method: "DELETE" });
    state.selectedPresetId = "";
    await refreshPresets();
    setMessage("已删除选中的保存参数。");
  } catch (error) {
    setMessage(error.message, true);
  }
}

async function submitTask() {
  const workflowId = currentWorkflowId();
  if (!workflowId) {
    setMessage("请先填写 Workflow ID。", true);
    return;
  }
  try {
    const { params, files } = collectParams({ includeFiles: true });
    const payload = {
      apiKey: currentApiKey(),
      workflowId,
      presetId: state.selectedPresetId || null,
      params,
    };
    const data = files.length
      ? await submitWithFiles(payload, files)
      : await api("/api/submit", {
          method: "POST",
          body: JSON.stringify(payload),
        });
    setMessage(`已加入本地队列: ${data.job.id}。队列会保证最多 3 个 RunningHub 任务同时运行。`);
    await refreshJobs();
  } catch (error) {
    setMessage(error.message, true);
  }
}

async function submitWithFiles(payload, files) {
  const form = new FormData();
  form.append("payload", JSON.stringify(payload));
  for (const item of files) {
    form.append(item.field, item.file, item.file.name);
  }
  return api("/api/submit", {
    method: "POST",
    body: form,
  });
}

async function refreshJobs() {
  try {
    const data = await api("/api/jobs");
    const body = $("jobsBody");
    body.innerHTML = "";
    for (const job of data.jobs || []) {
      const downloads = (job.downloads || [])
        .map((item) => `<div><a href="${escapeHtml(item.url)}" target="_blank">${escapeHtml(item.outputType || "output")}</a><br><span class="mono">${escapeHtml(item.path || "")}</span></div>`)
        .join("");
      const row = document.createElement("tr");
      row.innerHTML = `
        <td class="mono">${escapeHtml(job.id.slice(0, 10))}</td>
        <td class="mono">${escapeHtml(job.workflowId || job.request?.workflowId || "")}</td>
        <td class="mono">${escapeHtml(job.taskId || job.request?.taskId || "")}</td>
        <td>${escapeHtml(job.status || "")}${job.error ? `<div class="error-text">${escapeHtml(job.error)}</div>` : ""}</td>
        <td>${escapeHtml(job.remoteStatus || "")}</td>
        <td>${downloads}</td>
        <td>${escapeHtml(formatDateTime(job.updatedAt))}</td>
      `;
      body.appendChild(row);
    }
  } catch (error) {
    setMessage(error.message, true);
  }
}

async function init() {
  $("loadWorkflow").addEventListener("click", loadWorkflowParams);
  $("savePreset").addEventListener("click", savePreset);
  $("presetSelect").addEventListener("change", loadSelectedPreset);
  $("deletePreset").addEventListener("click", deleteSelectedPreset);
  $("submitTask").addEventListener("click", submitTask);
  $("reloadSettings").addEventListener("click", loadSettings);
  $("saveSettings").addEventListener("click", saveSettings);
  $("paramsBody").addEventListener("change", (event) => {
    if (!event.target.classList.contains("image-file")) return;
    const input = event.target;
    const file = input.files && input.files[0];
    const index = input.dataset.index;
    const label = document.querySelector(`[data-file-label="${index}"]`);
    const pathInput = document.querySelector(`.image-path[data-index="${index}"]`);
    if (label) label.textContent = file ? file.name : "未选择新图片";
    if (file && file.path && pathInput) pathInput.value = file.path;
  });
  $("paramsBody").addEventListener("click", (event) => {
    if (!event.target.classList.contains("delete-param")) return;
    deleteParam(Number(event.target.dataset.index));
  });
  await refreshPresets();
  await loadSettings();
  await refreshJobs();
  setInterval(refreshJobs, 3000);
}

init();
