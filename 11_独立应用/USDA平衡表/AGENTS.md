# USDA 平衡表补充规则

本目录是 market-data 仓库内的正式 USDA 子项目。按[根规则](../../AGENTS.md)和[开发与发布规范](../../07_docs/03_标准开发与生产发布规范.md)执行。Registry 项目为 `usda`，普通 business 无强制 integration，可用 Scope Gate `--project usda` 检查范围。

## 开发边界

- 使用本地 market-data 基线与独立 worktree，禁止嵌套 Git 仓库或另建同级 USDA 项目。服务器只负责生产运行。除授权的紧急故障修复外，不直接改线上代码。
- 遇到版本分叉，先核对内容、Git diff 和哈希，按差异合并，禁止整目录互相覆盖。线上紧急修复须同步回本地、完成测试并纳入正式基线后再开发或部署。
- 服务器地址由环境变量注入，正式入口使用 `USDA_DASHBOARD_URL`。不得硬编码公网 IP。版本库只保留 `.env.example`，不提交 `.env`。

## 按改动验收

- 数据更新按[USDA 月度更新手册](../../07_docs/06_日常运行与数据更新手册.md)执行。保护正式数据 `public/data/` 下的 `index.json`、`report_version.json`、`presentation_changes.json`、`matrix/` 和 `snapshots/`。修改或清理原始数据及月度快照前，核对构建、月修比较和展示页依赖，禁止清空正式数据。
- 年度供需页内部切换豆系和菜系，保持看板左侧导航结构。资源和跳转须兼容 `VITE_BASE_PATH=/usda/`。
- 修改 USDA 应用后运行前端测试、TypeScript 检查和生产构建。按根规则验证文档、治理或数据任务。涉及 Dockerfile、docker-compose.yml、依赖、字体或部署配置的变更，发布时重建对应镜像，仅操作目标服务。
- 生产单独授权。用 Nginx 提供 `Vite build` 静态产物，禁用 Vite 开发服务器。禁止在正式目录构建或直接覆盖代码。按根规则使用候选已验收的同一镜像切换，部署后验证 `/usda/`、`/usda/presentation` 和 `/usda/data/index.json`。
