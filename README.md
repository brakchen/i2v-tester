# RunningHub ComfyUI Local Runner

一个本地 Flask + Jinja + Bootstrap 页面，用于读取 RunningHub ComfyUI 工作流 JSON，展示可填写节点参数，保存多份参数，并按最多 3 个并发任务提交、轮询和下载结果。数据使用 PostgreSQL 存储。

## 启动

```powershell
cd C:\Users\chen\WebstormProjects\runninghub
$env:DATABASE_URL = "postgresql://user:password@host:5432/database"
$env:RUNNINGHUB_API_KEY = "你的 RunningHub API Key"
python .\app.py
```

打开：

```text
http://127.0.0.1:8765
```

页面里也可以临时填写 API Key。API Key 只用于本次请求，不会写入保存文件或日志。

Bootstrap CSS 已 vendored 到 `web/vendor/bootstrap/bootstrap.min.css`，页面离线可用，不依赖 CDN。

## 数据存储

- PostgreSQL 表名以 `runninghub_` 开头，文档内容存储在 `doc jsonb` 字段。
- `workflows`：缓存 RunningHub 工作流 JSON 和解析后的可填写参数。
- `presets`：保存的多份参数快照。
- `jobs`：本地任务队列和每次发起任务的参数快照。`id` 是本地任务 ID，`workflowId` 绑定工作流，RunningHub 返回 `taskId` 后会写回到顶层 `taskId` 和快照 `request.taskId`，因此一个 `workflowId` 可以对应多条 `taskId` 执行记录。
- `media_assets`：本地图片来源、服务端缓存路径、RunningHub 上传后的 `fileName`。
- `outputs`：查询接口返回的结果 URL 和本地下载路径。
- `events`：保存参数、发起任务、上传图片、完成、失败等事件日志。
- `settings`：本地目录、轮询间隔和并发配置；不会保存 API Key 或数据库密码。
- `downloads/`：查询接口返回的 `results[].url` 下载结果。
- `data/uploads/`：浏览器选择图片后，本地服务保存的上传副本。

## 配置文件

启动时会读取项目根目录的 `config.json`。可以在这里修改下载目录，数据库连接推荐通过环境变量 `DATABASE_URL` 注入：

```json
{
  "downloadsDir": "D:/runninghub_outputs",
  "databaseUrl": ""
}
```

相对路径会按项目根目录解析。命令行参数 `--downloads-dir`、`--data-dir`、`--uploads-dir`、`--poll-interval`、`--max-concurrent` 会覆盖配置文件。

页面里的“配置”面板会修改 PostgreSQL 中的 `settings` 记录，并立即更新运行中的下载目录、上传缓存目录、轮询间隔和本地并发上限。`dataDir` 和数据库标识在页面中只读，避免在线切换数据库造成状态迁移风险。

## 说明

页面点击“获取工作流参数”后，会调用 `POST /api/openapi/getJsonApiFormat` 并从 `data.prompt` 解析 ComfyUI 节点 `inputs`。形如 `["节点ID", 0]` 的输入会被识别为节点连接并跳过，其余字段会作为可填写参数展示。

参数表中的“删除字段”只会从当前编辑视图移除该字段，保存和提交时也不会包含它。重新点击“获取工作流参数”会重新从接口加载完整字段。

`LoadImage.inputs.image` 会被识别为图片上传字段。页面可以点击“选择图片”，提交时本地服务会先把图片上传到 RunningHub 的 `/openapi/v2/media/upload/binary`，然后把返回的 `data.fileName` 写入对应节点的 `fieldValue` 再发起任务。普通浏览器不会暴露原始文件绝对路径，所以页面也提供了“本地图片绝对路径”输入框；如果填写该路径，服务端会直接读取这个路径上传。

点击“提交当前参数”会先进入本地队列。本地服务最多同时向 RunningHub 保持 3 个运行中任务，任务完成或失败后才会释放槽位并提交下一个排队任务。

服务启动时会读取 PostgreSQL 中未完成的任务。配置了 `RUNNINGHUB_API_KEY` 时会继续轮询已有 `taskId` 的任务，查询到 `SUCCESS` 后下载 `results[].url` 并记录本地路径；没有 `taskId` 的排队任务会重新提交。未配置 `RUNNINGHUB_API_KEY` 时，未完成任务会标记为 `blocked_missing_api_key`，避免静默失败。
