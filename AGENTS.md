# market-data 开发与部署规则

## 按任务选择入口

- 从[文档索引](07_docs/00_文档索引与适用范围.md)选择本次需要的规范。依次遵循根 AGENTS.md、已授权任务范围与项目契约、[开发与发布规范](07_docs/03_标准开发与生产发布规范.md)。专项契约只能收紧保护。清单、手册和模板辅助执行，archive 不在执行权威链中，legacy-sources 仅供追溯。
- 先确定交付物、可写范围和验收依据。只读分析直接查证，不启动开发或发布流程。遇阻时在授权内尝试可行方案。必要预检失败时停止正式操作，说明具体缺口、影响和恢复步骤。
- 超过简单文本修改的任务，先按[环境规范](07_docs/05_执行环境与跨环境传输规范.md)第 3 节完成并输出预检。核实系统、Shell、目录、Git 根、HEAD、分支、工作区状态、输入身份和所需工具与权限。按六类环境核对可达性，跨环境传输后复核身份。中文路径、文本、JSON 和 Markdown 严格验证 UTF-8 往返，损坏即停。
- 不得自行安装软件、创建替代文件、猜测输入或复制来源不明的同名文件、改 PATH、扩大权限或绕过身份与主机校验。长命令在前台运行，外层超时留足余量，以退出码和回执判断结果。超时或输出暂为空时先查原任务状态，避免重复执行。

## 数据与文件

- 遵循[项目边界](07_docs/01_系统架构与项目边界.md)与[数据规范](07_docs/02_数据与输出规范.md)。沿用编号目录，核心代码、入口和页面分别放在 `03_src/agri_research_agent/`、`04_scripts/`、`05_apps/`。保留 `02_configs/`、`07_docs/`、`08_tests/`、`09_deploy/`，不得重建旧的无编号目录。
- 不改写 `01_data/manual/` 的人工原件，不清空 `01_data/`。更新数据按[运行手册](07_docs/06_日常运行与数据更新手册.md)走对应入口，验证候选、可恢复性及发布后的实际读取。数据更新不替换代码，代码部署不触发数据更新或 FULL DAILY。
- 删除、覆盖、迁移、同步或替换容器前，只读核对目标、运行引用和恢复来源，说明影响、备份位置、回滚方案及服务影响。默认禁止 `docker system prune`、`docker volume prune`、`docker image prune -a`、覆盖服务器 `.env`、删除正式容器或镜像、唯一有效备份及递归删除正式项目。

## 开发与验收

- main → feature/fix branch → implementation → automated tests → required CI → main。main 只作干净镜像。用独立 worktree 开发，可用 `start_project.py --project <id> --branch feat/<name> --worktree <path> --create`，直接创建 feature/fix branch 同样合法。
- 开发前用 `git fetch origin` 和 `git ls-remote origin refs/heads/main` 核验基线，聊天历史 SHA 不是执行权威。START / RESUME 会 fetch 并写 local Git metadata，不是纯 read-only。开发启动不依赖无关 local main checkout 是否 clean、mirror。runtime_target=none 不要求 runtime root、marker 或 production evidence。
- Registry 用于项目登记、维护责任、影响和测试映射。缺 owner 不阻止启动，已授权的普通任务无需重复确认提交或推送。PROJECT_EXISTENCE_APPROVAL_REQUIRED = NO，ORDINARY_BUSINESS_NEEDS_HUMAN_APPROVAL = NO，REGISTRY_IS_HARD_AUTHORIZATION = NO，STAGED_GOVERNANCE_MIGRATION_REQUIRED = NO。
- 本地先跑相关测试并审查差异。Business 跑 scoped required tests，Shared/Infra 加 impact/consumer tests，Governance/CI 加治理与平台测试，由 Repository Maintainer/Admin 审查接纳（MAINTAINER_REVIEW_REQUIRED = YES）。
- main 必须通过 `trusted-main-admission-v1`。保留全部 required tests，包括 trusted、future、impact、candidate 新增或修改测试及平台检查。Windows 专项用 windows-2022。失败、跳过或缺失均不通过，禁止绕过 Ruleset 或用人工审查覆盖失败。
- Strict/Governance 由 Hosted CI 对精确候选执行一次完整回归。ALL_GREEN 要求同次 run/attempt 完整收集、零失败、零跳过。提交或 main 变化后重新取证。历史对照只用于诊断。按规范与密封计划选择 none / ci-wiring / full 演练。可选 `complete_project.py --candidate-record <记录>` 仍执行全部 required tests 与签名容器门禁。
- 交付时简述修改文件、原因、验证结果、Git 操作和未决风险，交代数据写入、服务器访问及部署情况。区分本地测试、CI、main 接纳与上线状态。

## 仅在获授权的生产任务中执行

- main != production，生产单独授权。核验 Approved identity、Commit/Tree/Image、Manifest、rollback、fresh grant 和运行环境。按[运行身份合同](09_deploy/runtime_identity/说明.md)严格比对制品身份和运行语义，保留原始证据。工具与应用的提交可分别核验。
- Windows 本地没有 Docker、Podman 或 WSL 属于正常状态，本地不负责生产镜像构建，不得再建议用户安装 Docker Desktop、Podman 或 WSL。仅从获批隔离源码构建一次，候选与正式部署直接使用同一个镜像 ID，禁止在正式业务目录构建。
- 服务器只部署一个 market-data 目录，USDA 从仓库内 `11_独立应用/USDA平衡表/` 构建。只读部署限制代码获取，运行内容可写。部署原样保护 `01_data/`、`.env`、`10_logs/`、`06_outputs/`。
- candidate 不写 production。隔离项目、容器和网络，端口仅绑定 localhost，不加入生产网络。只读挂载获准的不可变输入，只写候选自己的隔离空间，保护生产 CNF、AM 结果和历史数据。
- 依规范第 14 节分类。ROUTINE_STATELESS 无新增持久状态或迁移。ADDITIVE_REVERSIBLE 须证明历史兼容、无需逆向迁移、回滚保留新数据且再次升级可读。两类均须完成适用的自动检查，免完整回滚演练和专项恢复验证。IRREVERSIBLE / DESTRUCTIVE / UNKNOWN 须严格迁移与恢复验证、独立授权，未知不得通过，破坏性证据不得人工降级。
- 候选启动后与正式切换后分别核验身份、挂载、网络、写入隔离、健康与 HTTP。候选机器检查和维护者对 UI、图表和业务语义的验收通过后才能切换。正式机器检查、维护者最终验收通过后登记。低风险 UI 可选 MANUAL 或 AUTOMATED，手工验收无需 Playwright/Chromium。WAITING_FOR_MAINTAINER_UI_ACCEPTANCE 表示仍待验收。
