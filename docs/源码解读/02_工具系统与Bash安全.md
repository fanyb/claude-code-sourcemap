# Claude Code 源码解读：工具系统与 Bash 安全

## 📍 核心文件：`src/Tool.ts`, `src/tools/BashTool/`

### 1. 标准化契约 (Provider 架构)
- **强类型接口**：`Tool<Input, Output>` 定义了 LLM 调用的“说明书”（Input Schema）和执行结果的标准化格式。
- **Context 注入**：工具执行时不持有状态，所需的资源（文件 I/O、全局 Store）全由 `ToolUseContext` 动态注入。

### 2. Bash 执行的高级实现
- **Async Generator 流**：`runShellCommand` 采用异步生成器，实时将 Stdout/Stderr 进度推送到 UI，类似于 SSE 协议。
- **大数据处理**：输出超过 64MB 时自动落盘（Out-of-band Storage），仅向模型返回文件路径引用，防止内存溢出。
- **语义化结果**：系统不只看 Exit Code，会通过内容分析（如 Git 锁冲突）给出人类可读的解释。

### 3. 硬核安全审计 (Defense in Depth)
- **防解析差异 (Parser Differential)**：严防 `\r`、Unicode 空格、中缀 `#` 等可能导致 JS 解析器与 Bash 行为不一致的字符。
- **混淆检测**：通过精密的状态机识别 `""--output` 这种利用字符串拼接绕过过滤的攻击。
- **双轨制审计**：首选正则快速扫描，必要时降级到 Tree-sitter AST（语法树）深度分析，平衡性能与准确性。

### 4. 权限与 RBAC 规则
- **命令前缀提取**：系统会自动学习用户习惯，建议针对 `git commit` 或 `npm run` 创建通配符规则，减少交互干扰。
- **封杀特权提升**：严禁为 `sudo`、`eval`、`xargs` 等危险命令创建自动授权规则。
