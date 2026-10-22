# Chat 页面设计与验证

更新日期：2026-10-21。本次是 PR3 后的 Chat 视觉与交互优化，不提前实现 PR4/PR5 的采集或持久化 Agent Session。

页面沿用工单工作台的深蓝导航、雾白底色和绿色强调色。桌面使用会话列表与对话主区；960px 以下将会话列表收进对话框，预设和操作人设置在所有尺寸均可访问。新对话展示提问引导卡片，选择后填入输入框供编辑，不直接发送。

保留 `/api/chat` 请求中的 `message`、`thread_id` 和响应中的 `reply`；PR5 已在独立 Agent 服务提供同形接口并完成真实模型验证（chat Session 按 thread_id 持久化、历史有界、未配置模型返回 503），但本页面仍默认连接旧 `k8sAgent.py`。

切换状态：工作台已默认把 `/api/chat` 代理到 `127.0.0.1:38900`。新服务已接入远程 Kubernetes MCP 与 Prometheus 的只读工具（列出/读取资源、Pod 日志、事件、`top`、固定指标；Secret 与越权 namespace 被拒），并保留 chat Session 与有界历史；**Chroma/RAG 知识库尚未接入**，旧项目的多智能体 Supervisor 路由也不再使用。左侧会话列表仍读浏览器 localStorage，后端历史可通过 `/internal/v1/sessions/{id}` 读取，UI 尚未改造。如需回滚，将 `CHAT_API_TARGET` 改回 `http://127.0.0.1:38888` 即可。继续读取原有 `k8s_agent_chat_history`、`k8s_agent_presets`、`k8s_agent_users` 本地存储键；操作人仍是消息和导出报告的本地标记。工单/Chat 切换继续保留已挂载组件和草稿。

消息正文支持复制、Markdown 表格、引用与代码高亮；模型输出继续经过 DOMPurify 净化。Enter 发送、Shift+Enter 换行，IME 组合输入期间的 Enter 不发送。设置与手机会话面板使用原生模态对话框，支持 Escape 关闭和焦点约束。Markdown 导出沿用报告内容；PDF 沿用浏览器打印入口，并补充长文打印时的页面高度与溢出样式。

## 验证记录

- `npm run build` 和差异空白检查通过。
- 浏览器检查 1440×960 桌面、390×844 手机及应用内默认窗口：新对话、已有历史、长消息、内部代码滚动、设置面板和会话入口；未发现页面横向溢出。
- 使用独立本地 HTTP 测试替身验证发送和加载状态、503 连接失败提示、换行消息、工单/Chat 切换后草稿保留、历史刷新恢复、自定义预设和操作人配置恢复、复制和 Markdown 文件下载。测试服务显式返回样本回复，不访问模型或集群，也不写工单数据库。
- 样本回复中的脚本及事件处理属性被移除，代码高亮节点正确生成。
- 对实际键盘处理函数检查普通 Enter、Shift+Enter、`isComposing`、IME `keyCode=229` 与普通按键。
- 本次未调用真实模型/MCP，未额外执行浏览器 PDF 保存流程。

## 页面预览

![桌面 Chat 页面](images/chat-workspace.png)

![手机 Chat 页面](images/chat-mobile.png)
