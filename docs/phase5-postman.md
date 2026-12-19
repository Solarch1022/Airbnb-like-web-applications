# Phase 5 · Postman 本地端到端验收

[Issue #18](https://github.com/Solarch1022/Airbnb-like-web-applications/issues/18) · [权限矩阵与本地账号](permission-matrix.md) · [Collection](../postman/Phase5-E2E.postman_collection.json) · [Environment 模板](../postman/Phase5-Local.postman_environment.json)

建议先用 A 熟悉 Runner，再用 B 和 C 演示新用户第一次注册。整套文件包含 117 个已保存的请求，覆盖 6 个认证操作和 24 个组织、房源、预订业务操作。全部角色的逐项权限核验另见[权限矩阵](permission-matrix.md)。

| 入口 | 运行方式 | 通过标准 | 持久数据变化 |
| --- | --- | --- | --- |
| A · 四账号主流程 | 运行整个 A 文件夹，1 次迭代 | 103 项通过，停在 A103 | 复用两个组织和两套专用房源，每轮留下 4 笔已取消、1 笔已拒绝。两套房源下线，三晚均释放 |
| B · 发送注册验证码 | 手动 Send 一次 B01 | 1 项通过，终端收到验证码 | 新邮箱对应一个待验证账号 |
| C · 完成新用户注册与首次发布 | 收到验证码后运行整个 C 文件夹 | 13 项通过，停在 C13 | 完成该账号，新增一个组织和一套最终下线的房源 |

## 1. 确认服务

从仓库根目录打开 Terminal，执行 `curl -fsS http://127.0.0.1:8080/health`。如果已有 `"status":"ok"`，环境是 `development` 或 `test`，并且 Step 1 已通过，直接进入第 2 步。

全新本地环境需要先安装项目依赖，打开 Docker Desktop，再运行以下命令。账号准备脚本可以复跑，使用原有本地密码，校验组织角色并创建新登录会话。

```bash
docker compose up -d dynamodb-local
export DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000
export AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=true
.venv/bin/python -m scripts.phase5_local
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

保持 Uvicorn 终端打开。数据库用 8000，API 用 8080。主流程不会自动执行账号准备脚本。

## 2. 导入到桌面版 Postman

1. 在当前 Workspace 左上角选择立方体图标 **Items in Cloud**。看到 **Work with Git / Open Folder** 时先切出 **Local Files**。使用你自己的测试工作区，资源可能随工作区同步。
2. 点击左侧搜索框旁的 **Import**，或把 `postman/` 下两个 JSON 同时拖进导入窗口。只导入 [Collection](../postman/Phase5-E2E.postman_collection.json) 与 [Environment 模板](../postman/Phase5-Local.postman_environment.json)。不要导入密码文本。参阅 [Postman 导入说明](https://learning.postman.com/docs/getting-started/importing-and-exporting/importing-data/)。
3. 展开 **Collections**，确认看到 **Phase 5 · 预订全流程 E2E（本地）**，包括 A、B、C 三个文件夹。若找不到，清除左侧过滤条件，并在顶部搜索 Phase 5，避免反复导入 Copy。
4. 展开 **Environments**，点击 **Phase 5 Local**。再从右上角环境选择器选中同名环境。不要沿用 Phase 4 Local。

## 3. 配置本地值

在仓库上一级的 `Airbnb-Phase5-本地测试账号.txt` 找到对应小节。将 `password =` 右侧的内容填进 **Value**，保留密码中的 `-` 和 `_`。不要输入等号、空格、引号或变量名。只使用本地值，避免点 **Share**，不要导出填好密码的环境。参阅 [Postman 本地值和共享值](https://learning.postman.com/latest-v-12/docs/use/send-requests/variables/share-variables)。

| 环境变量 | A 文件夹需要的值 |
| --- | --- |
| `baseUrl` | 保留 `http://127.0.0.1:8080`，末尾不加斜杠 |
| `adminAPassword` | [Admin A] 的密码，登录 phase5.admin.a@example.com |
| `guestAPassword` | [Guest A] 的密码，登录 phase5.guest.a@example.com |
| `guestBPassword` | [Guest B] 的密码，登录 phase5.guest.b@example.com |
| `adminBPassword` | [Admin B] 的密码，登录 phase5.admin.b@example.com |
| `signupEmail`、`signupPassword`、`signupOtp` | A 不使用，先保留模板值 |

邮箱已在 Collection 的 Variables 中。房源 ID、订单 ID、会话令牌、幂等键和日期由脚本在本次运行中维护。单独打开后续请求看到红色占位符是正常现象。不要用 AI 面板补写这些变量，也不要逐条 Send 主流程。

## 4. 运行 A 并验收

1. 在 Collections 展开 Phase 5，点 **A · 四账号主流程** 旁的 **… → Run folder**，或先打开文件夹再点击 **Run**。也可从 Collection 顶部 Run 进入，只勾选整个 A。默认从 A01 顺序运行，A103 会结束本轮，B 和 C 需要单独操作。
2. 选择 **Functional → Local**，环境为 **Phase 5 Local**。Iterations 填 1，Delay 填 0，不选数据文件，按默认顺序全选 A01 到 A103。不要启用 Cloud 或 Schedule。
3. 开启 **Stop run if an error occurs**，关闭 **Keep variable values**。初次人工检查可以打开 **Persist responses for a session**，只查看非敏感业务响应。录屏时建议关闭该选项并开启 **Turn off logs during run**。参阅 [Postman Runner 设置](https://learning.postman.com/docs/tests-and-scripts/running-collections/intro-to-collection-runs/configure-collection-run/)。
4. 点击 **Run**。以 **Passed 103、Failed 0、Skipped 0、Errors 0** 和最后一条 **A103** 为准。遇到断言失败会提前停止，只看 Errors 不能判断是否通过。
5. 在 **Run results → All → List** 中点击结果行查看测试名、状态码与 Response。进入请求编辑器点 Send 会产生另一笔独立调用。只有绿色 PASS 且符合本行预期才算成功。

| 编号 | 人工检查 | 预期 |
| --- | --- | --- |
| A01–A16 | 服务、异常令牌、四次登录和独立会话 | A02–A04 为 401。之后四个身份均登录成功 |
| A17–A25 | 组织 A 和 B | 复用 Step 1 的组织创建键，返回 201。Guest A 是 A 的 member，Guest B 无组织。跨组织访问返回 403 |
| A26–A36 | 临时草稿 | 先拒绝不完整发布和越权修改。A33 旧版本返回 409。归档后永久删除返回 204，之后读取为 404 |
| A37–A51 | 发布和匿名查房 | A 发布 INSTANT，B 发布 REQUEST。A48 同时查到两个 ID。A50 超过人数时 eligible 为 false，A51 无效日期返回 422 |
| A52–A56 | 阻止自订、未登录下单、错误报价和超员。两人同时抢订 | A56 的主请求为 GET 200。展开 PASS 名称看到两位顾客中一位 201、一位 409，胜者可以变化 |
| A57–A71 | 核对抢订、重试和补订 | A57 只有指定三晚被占用。A61 重试为 200 且订单号相同。A65 全部释放。A66 补订后重放旧取消，A68 仍占用，A71 最终释放 |
| A72–A80 | 两人申请相同日期 | A76 仍可订，申请人不能自批。只有 Admin B 队列同时包含本轮两笔申请 |
| A81–A94 | 批准、冲突、拒绝、取消、撤回 | A83 房晚关闭。A84 返回 409，A85 第二笔仍是 PENDING。A86 拒绝。A87 旧撤回被阻止。A91、A94 均重新可订 |
| A95–A103 | 历史与下线 | 两位顾客只能读取自己的订单。A99、A102 为 404，A103 搜索结果不包含两套专用房源 |

A56 在 After response 中用两次异步 [pm.sendRequest](https://learning.postman.com/latest-v-12/docs/tests-and-scripts/write-scripts/postman-sandbox-reference/pm-send-request) 提交相同日期、不同登录与幂等键的预订。两次调用都发出后再判断结果。A 一轮有 103 条已保存请求，实际 105 次 HTTP 调用。这项测试验证并行提交的外部结果，数据库事务交错、回滚及入住当天的取消限制另由[集成测试](booking-lifecycle.md)覆盖。

默认入住日为 Perth 当地今天加 35 天，2 位客人住 3 晚，每晚 AUD 120.50，总计 AUD 361.50。退房日不占用。A57、A68、A83 可核对 `unavailable_dates` 中的三个日期，A71、A91、A94 应为 `[]`。通过后可再 Run 一次，核对复用相同房源且新订单编号不同。

## 5. 单独演示新用户注册

A 复用现有账号和组织。要演示从零注册、创建组织、发布第一套房源，先发送 B01，再运行 C。每次演示会留下一个新用户、一个组织和一套已下线的房源。

1. 确保能看到 API 的终端。若 8080 正在后台运行，可在 VS Code 的仓库根目录另开一个终端，使用下面命令，并临时将 **Phase 5 Local → baseUrl** 改成 `http://127.0.0.1:8081`。两个进程连接同一个本地数据库。
2. 填写未使用的 `signupEmail`，例如首次使用 `phase5.signup.001@example.com`，下次换成 002。设置独立的本地测试 `signupPassword`。不要复用真实密码。
3. 打开 **B → B01**，点击 **Send** 一次。在 Uvicorn 终端中找到与该邮箱对应的六位验证码。测试邮件只打印到终端。已有账号也可能返回 200 且不会发码。
4. 在 10 分钟内把验证码填进 `signupOtp`，保留开头的零。不要单独 Send C01。选中 **C · 完成新用户注册与首次发布**，整组运行 1 次。
5. 确认 **13 Passed**。C01 必须得到注册令牌。C03 重复使用令牌应返回 401。C07 新用户成为管理员。C10 发布，C11 公开可见，C13 下线后返回 404。
6. 清除 `signupOtp`，将 `baseUrl` 恢复成 8080。如果额外启动了 8081，在对应终端按 Control+C 关闭。不要把密码、验证码、Authorization、登录响应或含这些值的运行报告录屏或分享。

```bash
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 \
AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=false \
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8081
```

## 6. 遇到问题时

- **连接失败**。先检查 `/health` 和 8000 上的 DynamoDB Local。若 A03 返回 500，请确认服务从含 Step 1 修复的分支启动。
- **A01 停止或登录返回 400**。检查右上角环境、本地密码和大小写。A05、A08、A11、A14 分别对应 Admin A、Guest A、Guest B、Admin B。不要把密码填到 Collection Variables。
- **响应区没有正文**。先看是否打开了本次 Run results。若未保留响应，启用 Persist responses for a session 后重跑。在注册和登录步骤不要展示响应。
- **中途停止后日期仍被占用**。从 A38、A42 的 URL 确定两套专用房源 ID，仅处理本轮记录。在 [Swagger](http://127.0.0.1:8080/docs) 用对应 Guest 的 `POST /auth/login` 和 `POST /auth/refresh` 获取访问令牌，在 Authorize 输入 access_token。用 `GET /me/bookings` 核对房源 ID、入住日和本轮创建时间。再用 `GET /bookings/{booking_id}` 核对当前状态。确认归属后只对本轮 PENDING 或 CONFIRMED 记录调用 `POST /bookings/{booking_id}/cancel`，请求体分别用 `{"expected_status":"PENDING"}` 或 `{"expected_status":"CONFIRMED"}`。已确认订单仅在入住日前允许取消。核对房晚重新开放后，从 A01 重跑。不要批量清空原有订单或归档两套复用房源。
- **注册 OTP 未通过**。C01 即使返回 200 也需要有效 registration_token。核对邮箱、终端及六位验证码。若 C02 已成功，原令牌无法重用，重新演示请换新邮箱。

## 7. 本地验证记录

2026-12-19 使用 Newman 6.2.3、真实 Uvicorn 和隔离的 DynamoDB Local 表验证。最终文件通过 Postman Collection v2.1 Schema 校验。连续运行 A 文件夹和整个 Collection 均止于 A103，每轮 103 项通过，零失败。两轮的并发胜者分别为 Guest A 和 Guest B。B01 与 C01–C13 合计 14 项通过。检查数据库时没有剩余占用房晚，所有演示房源已下线。测试完成后已清理临时表。

原有 8080 服务仅执行 A01–A25，25 项通过。完整业务写入和注册均在隔离环境验收。缺少密码或不在允许范围的地址会在发送请求前停止，错误密码会在登录步骤停止。此记录不包含桌面 Postman 的人工验收或线上部署验证。
