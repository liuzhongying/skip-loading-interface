# Skip Loading Interface

Internal MVP for replacing direct Excel edits with a small request interface.

## Flow

1. Users submit a `STOP` or `RESUME` request for a `Run_Num`.
   They can optionally assign a checker name for easier queue filtering.
2. Every submission creates a request record and preserves earlier submissions.
3. `Remark / Purpose` is mandatory for audit and traceability.
4. `Create Time` is captured automatically when the user submits a request.
5. A Checker decision updates a pending request and records the decision in `request_events` in the same transaction. Each request accepts one decision.
6. Effective Records shows the latest effective approved record for each `Run_Num`.
7. Legacy history Excel can be imported. The importer keeps only the last row per `Run_Num`, marks it as `approved`, and uses import time as `Create Time`.

## Business Rules

- `STOP` defaults `End_Date` to `2099-12-31`.
- `RESUME` defaults `End_Date` to yesterday.
- `RESUME` requires `End_Date` to be before today.
- `Remark / Purpose` is always required.
- Pending requests can be filtered by assigned checker name in the Checker Queue.
- Dashboard metrics show `Pending`, `Effective Records`, `Current STOP`, and `Current RESUME`.
- The database keeps all history for each `Run_Num`.
- Import History allows blank legacy fields such as Maker, Checker, Remark, and POD.
- Effective Records includes legacy records with an `exported` status. Their original Export Batch remains visible in the history.

## Docs

- [Use Case Running Status](docs/use-case-running-status.md): explains how to decide whether a use case is still running from Skip Loading, TASKS, DAG Scheduler, and `VM_alive_days`.

## Run Locally

Recommended on Windows:

```text
Double-click run_server.cmd
```

Keep that command window open while using the interface.

First-time setup on a normal work computer:

```text
Double-click setup_windows.cmd
```

For colleagues on the same office network:

```text
Double-click run_lan_server.cmd
```

Then ask IT or run `ipconfig` to find your computer's IPv4 address. Colleagues can open:

```text
http://YOUR-COMPUTER-IP:8000
```

Use the bundled Codex Python runtime if system Python does not have `openpyxl`:

```powershell
& "C:\Users\melop\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" app.py
```

Then open:

```text
http://127.0.0.1:8000
```

Data is stored in:

```text
data/skip_loading.db
```

JSON exports are written to:

```text
exports/
```

## Linux VM 上使用 SQLite 和 Jupyter Server Proxy

将项目解压到 VM 的本地持久磁盘。打开 Jupyter 的 New → Terminal，进入包含 `app.py` 的目录。首次使用时检查 Python 3.12 和依赖。

```bash
python3 --version
python3 -m pip install -r requirements.txt
python3 run_vm_sqlite.py
```

启动器固定使用 SQLite 和 `127.0.0.1:8766`，忽略 Omnibase dataset 设置。请保留同目录的 `omnibase.py`，SQLite 模式只需安装 openpyxl。启动时核对打印的数据库路径和 new / existing 状态。默认使用项目下的 `data/skip_loading.db`。若已有其他位置的数据库，在启动前执行以下命令并替换实际路径，每次启动都要指向同一文件。

```bash
export SKIP_LOADING_DB_PATH="/absolute/path/to/skip_loading.db"
```

选择支持 SQLite 文件锁的持久本地目录，避开 /gcs、临时目录和网络共享盘。新文件会建立空表，Omnibase 历史需要另行迁移。升级时保留原数据库，停服备份后再替换程序文件。

保持 Terminal 运行，将 Jupyter 地址从 `/tree` 开始的部分换成 `/proxy/8766/`。Ctrl+C 停止服务。重启后核对数据库路径及历史记录。团队应通过获授权的入口访问同一个 App 实例。每人的独立本地磁盘会产生不同数据库。

## Run behind Jupyter Server Proxy (manual configuration)

With Jupyter Server Proxy enabled, run `python app.py` from the project folder in the Jupyter terminal. Open `<Jupyter server base URL>/proxy/8000/` in your browser, including the final slash. Use the server base URL before routes such as `/tree` or `/lab`. For team use, have the platform administrator configure access to a shared App instance.

To place SQLite on a persistent local disk, set `SKIP_LOADING_DB_PATH` to the full path of its database file before launching.

## Omnibase storage

On the Jupyter VM, use Python 3.10 or later and run the following from the project folder in a Bash terminal. Replace `PROJECT_ID.DATASET_ID` with the BigQuery project and dataset for the App.

```bash
python -m pip install -r requirements-omnibase.txt
export SKIP_LOADING_OMNIBASE_DATASET='PROJECT_ID.DATASET_ID'
export SKIP_LOADING_OMNIBASE_PREFIX='skip_loading_uat'
python app.py
```

The VM's Application Default Credentials must be able to run BigQuery jobs and create, read, and modify the App's tables and view. Set `SKIP_LOADING_OMNIBASE_LOCATION` if the location is supplied by the platform. Otherwise the App reads it from the dataset metadata. The optional prefix defaults to `skip_loading`. Without a dataset setting, the App uses SQLite.

On startup, the App creates the requests, request submissions, request events, DAG, TASKS, MC, and write guard tables if needed. The tables start empty when using a new prefix. Existing SQLite records require a separate migration. Check the dataset's default table expiration before using the tables for persistent records, including the request submission keys.

One App instance queues simultaneous writes and commits each write as a transaction. If two App instances conflict, BigQuery may roll back one transaction and the App asks that user to retry. Approval checks that the request is still pending and saves the decision event in the same transaction. Route all writes through the App to preserve these rules.

The New Request form reuses its submission key when you retry the same content on the same open page. API clients can send a 32-character lowercase hexadecimal `idempotency_key` in the request JSON and reuse it on retries. The key and new request are saved together. A repeat with the same content returns the original request, and a repeat with different content returns HTTP 409.

Downstream jobs can query `PROJECT_ID.DATASET_ID.skip_loading_effective_requests` with the default prefix. The view returns the latest approved or historically exported request per Run_Num. Downstream jobs need their own read permissions and must be configured to use the view.

## 未确认事项

- [ ] **TASKS 的业务 key**。确认 `task_id` 是否全局唯一，还是不同 DAG 可以使用相同的 `task_id`。如果可以重复，App 和下游查询需要统一按 `dag_id + task_id` 取最新版本。
- [ ] **SQLite 存储验证**。VM 已有持久磁盘，待验证实际目录的文件锁、重启后数据保留及团队访问同一 App 的权限。另确认 `/gcs` 是否通过 GCS FUSE 挂载。

- [ ] **VM 依赖安装**。Jupyter Server Proxy 已启用。确认 VM 的 Python 环境已安装 `requirements.txt` 中的 openpyxl，必要时通过公司包源重新安装。

## DAG and TASKS approval

Enter a Maker and a different assigned Checker when submitting a change. Excel uploads through the App create one pending change per valid changed row. In the DAG or TASKS Checker Queue, enter your checker name, open the proposed values, and approve or reject the change. The queue shows pending changes only. Rejection requires a reason. Look up a DAG or TASKS key in History to see its approved versions and the Maker and Checker for each approval.

Pending and rejected changes live in the `config_changes` table. Approval adds the new version to the existing DAG or TASKS table and marks the proposal approved in one transaction. If the effective version changed after submission, the checker can reject the stale proposal and the maker can submit a new one from the current version. Existing rows remain effective throughout the rollout. Restart the App to create the proposal table with the configured prefix in Omnibase, or in the local SQLite database.

The queue uses the entered checker name, as in Skip Loading. A team deployment that needs verified maker and checker identities must supply authentication and role checks.
