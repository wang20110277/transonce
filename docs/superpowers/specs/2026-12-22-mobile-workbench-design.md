# 移动应用开发工作台（Android / iOS）— 设计

- **日期：** 2026-12-22
- **状态：** v1 已落地（形态切换 / 项目识别 / 设备发现 / Flutter 镜像与 Web 壳预览 / 聊天联动；见「落地说明」节）
- **范围：** 本地工作台 Studio 新增「移动工作台」形态——按项目技术栈自动/手动切换 Android / iOS 开发面板，并支持应用预览。本设计只做工作台形态与预览链路，不改远程 DevOps 视图。

## 1. 现状与问题

**现状**

- Studio 工作台（`LocalWorkbench.tsx` 右栏）只有一套 Web 面板：编辑器 / 预览（静态 HTML iframe + dev server 运行模式）/ diff / 终端 / SSH，视口切换只有「Web / App（390×844 手机壳）」两档，本质都是浏览器页面预览。
- 后端 dev server 托管（`workspace_dev.py`）是 **Node 前端专用**：硬性要求 `package.json`，启动命令白名单只有 `npm run dev / npm start / yarn dev / pnpm dev`，`_missing_deps` 用 `npm` 装依赖。Android / iOS 项目一进 `start()` 就被「该目录没有 package.json」挡死。
- 终端（PTY）已经可用（`workspace_terminal.py`，进程生命周期归后端）——`flutter run`、`gradle`、`xcodebuild` 这类编译/运行命令在终端里能跑，但预览页签不认识它们，输出只是终端文本流。

**问题：用户想开发 iOS / Android 应用，并在工作台里预览。**

## 2. 已确认的决策

| 决策 | 选择 |
|---|---|
| 切换形态 | 按项目特征自动识别，用户可手动改。项目档案（conversations 元数据或 projects 表扩展）持久化偏好 |
| 移动预览的本质 | 封装本地 `adb`（Android）与 `flutter`（双端）链路，平台复用既有进程托管模式 |
| 首选技术栈 | Flutter 优先（一套代码预览 Android + iOS，macOS 后端宿主机可装工具链）；原生 Android（adb）次之；原生 iOS 预览 v1 限定 macOS 宿主 + 模拟器 |
| React Native / Expo | 计划内但排 v2 —— Expo dev server 本质是 Node 链路，可低费接入运行模式，等 Flutter 链路验证后再做 |
| 不做的事 | 不内置模拟器镜像、不做云端构建、不引 WebVM（WebVM 只服务浏览器无真机场景，排 v2 且仅移动工作台局部使用） |

## 2.1 关键架构决策：为什么选 Flutter 链路打头

评估过的四条路线：

| 路线 | 预览效果 | 工程量 | 风险 |
|---|---|---|---|
| **A. Flutter 设备/模拟器实时镜像**（`flutter run` + DevTools screencast / `flutter screenshot`） | 真实渲染，与真机一致 | 中 | 需要宿主机装 SDK |
| B. WebVM 起安卓模拟器 | 可用但重 | 大 | 体积 GB 级、性能差、离线分发难 |
| C. adb 屏幕录流（scrcpy 协议） | 真实 | 中 | 依赖 adb + 真机/模拟器 |
| D. Expo（React Native）浏览器预览 | 良好 | 小 | 只覆盖 RN 栈，不覆盖原生/SwiftUI |

**结论：** A + C 组合——`flutter run` 为统一预览链路（覆盖 Android + iOS 模拟器），adb scrcpy 镜像作为 Android 原生项目真机预览补充。Expo 按路线 B 的「小工程量」特性放 v2。理由：后端宿主机是 macOS（本仓库的开发环境即如此），Flutter 工具链一次安装覆盖双端；`flutter run` 的 hot reload 天然对齐 dev server 的「保存即刷新」心智模型，聊天「启动并预览」指令可以原样复用。

## 3. 总体形态

### 3.1 Studio 工作台形态切换

```
Studio 工作台头部新增「工作台形态」切换器：
  [ Web ] [ Android ] [ iOS ]
        （当前形态高亮；识别结果来自 §3.2，可手动覆盖，偏好持久化）
```

- 形态是**右栏 Studio 的视图层概念**（编辑器 / 终端 / git / 文件树不变），只切换预览面板与运行命令面板。
- 切到 Android / iOS 彣态时：
  - 预览面板换成 `MobilePreview`（§4）；
  - 「运行」按钮语义变为 `flutter run -d <deviceId>`（Flutter 项目）或 `gradle installDebug` + 模拟器启动（原生 Android）；
  - 视口切换器变为一组设备按钮（§4.2）。
- 形态偏好持久化：`localStorage("transonce.localworkbench.form")`；同会话自动识别 + 用户手动覆盖（改完存回）。

### 3.2 项目类型自动识别（后端）

新增 `workspace_project.py`（纯函数模块，与 `workspace_git.py` 同层）：

```python
def detect_project_type(workdir: Path) -> dict
# 返回 {"form": "web"|"android"|"ios"|"flutter", "confidence": "high"|"low",
#        "evidence": ["pubspec.yaml", "android/app/build.gradle"], "suggestedCommand": str}
```

识别规则（顺序判定，命中即返回）：

| 判定 | 证据 | form |
|---|---|---|
| Flutter | `pubspec.yaml` 且含 `flutter:` 依赖段 | flutter |
| 原生 Android | `gradlew` / `app/build.gradle` / `AndroidManifest.xml`（任一） | android |
| iOS（Xcode） | `*.xcodeproj` / `*.xcworkspace` 目录 | ios |
| RN/Expo | `package.json` 的 `dependencies` 含 `expo` / `react-native` | web（v1，提示可切 Android 面板） |
| 默认 | `package.json` | web |

端点：`GET /api/tenants/{tid}/workspace/project-type?root=<abs>`（perm `workspace.read`），识别结果与文件树首拉并行请求。

### 3.3 形态 × 页签矩阵

| 页签 | Web | Android | iOS |
|---|---|---|---|
| 编辑器 / 文件树 / git / diff / SSH | 不变 | 不变 | 不变 |
| 预览 | 静态 HTML / dev server iframe | **MobilePreview（§4）** | **MobilePreview（§4）** |
| 终端 | 不变（flutter/gradle/xcodebuild 可用） | 同左 | 同左 |
| 运行命令 | `npm run dev` 等白名单 | `flutter run -d <id>` / `gradlew installDebug` | `flutter run -d <id>` / `xcodebuild` |

## 4. 移动预览（MobilePreview）

### 4.1 预览形态与设备链路

三种预览形态，按项目与宿主机条件自动降级，UI 明确标注当前档位：

| 档位 | 链路 | 触发条件 |
|---|---|---|
| **L1 真机/模拟器镜像** | 后端起 `flutter run -d <deviceId>`（或 `gradle installDebug` + `adb`），屏幕经 §4.3 镜像通道推给前端 | 宿主机有对应 SDK + 设备/模拟器在线 |
| **L2 Web 壳预览** | Flutter Web（`flutter run -d chrome --web-port`）→ iframe 直连，沿用现有运行模式渲染 | 宿主机无 Android/iOS SDK，或用户显式选「Web 预览」 |
| **L3 原型帧预览** | 静态原型（现有 prototype 意图产物）在手机壳容器渲染 | 项目尚未可运行，设计阶段 |

L2 与 L3 复用现有 Preview 组件的 iframe 直连与手机壳样式；L1 是本设计新增的核心链路。

### 4.2 设备管理

- 新增 `GET /api/tenants/{tid}/workspace/devices`（perm `workspace.read`）：
  - 后端执行 `flutter devices`（有 flutter）+ `adb devices -l`（有 adb），合并去重（同一设备 adb 显示 `emulator-5554`、flutter 显示 `sdk gphone64 arm64 (emulator-5554)` 时按 transport-id 对齐）。
  - 返回 `{"items": [{"id": "emulator-5554", "name": "Pixel 8 API 34", "platform": "android", "type": "emulator" | "device", "available": true}], "toolchains": {"flutter": true, "adb": true, "xcodebuild": false}}`。
  - 工具链缺失时返回 200 + 空列表 + `toolchains` 布尔（前端展示引导安装，不报错）。
- 预览工具行：设备下拉（在线设备 + 「刷新设备」）+ 视口壳（iPhone 15 / Pixel 8 像素规格的 CSS 壳，仅影响镜像画面尺寸与摆放）+ 运行/停止/刷新。

### 4.3 屏幕镜像通道（L1）

方案：**MJPEG over HTTP**（逐帧 JPEG 流），理由：

- `flutter run` 自带 DevTools screencast（`--dart-define` 无关，`flutter screenshot` 单帧可达 60fps 手动重拍）；Android 侧用 `adb exec-out screencap -p` 循环（1–4 fps 起步，够「确认界面长相」用途）。
- 浏览器原生 `<img src="/api/.../screen-stream">` 即可渲染，无需 WebSocket / WebCodecs；后端逐帧喂 `FrameBuffer` 风格的环形缓冲。
- 交互回传（v1 只读）：v1 是「看」不是「远程操作」——点按映射到 adb input tap / flutter driver 属 v2。

端点设计（复用 workspace 路由层，perm `workspace.read`）：

```
GET /api/tenants/{tid}/workspace/preview/start   POST {root, deviceId, mode: "flutter"|"gradle"}
GET /api/tenants/{tid}/workspace/preview/status?root=        # running/starting/installing/stopped + port + frames
GET /api/tenants/{tid}/workspace/screen-stream?root=&token=  # MJPEG 流（img 标签直连）
GET /api/tenants/{tid}/workspace/preview/stop     POST
```

- 预览进程复用 `workspace_dev.py` 的进程注册表模式（同目录幂等 + stop 可停），但**不要求 package.json**——`workspace_mobile.py` 独立模块，`ALLOWED` 命令白名单为 `flutter run` / `gradlew`，`_needs_install` 对应换 `flutter pub get` / `gradle wrapper`。
- 依赖缺口自动安装：Flutter 项目检测到 `.dart_tool` 缺失或 `pubspec.lock` 与 `pubspec.yaml` 不一致 → 自动 `flutter pub get`（对齐现有 npm install 自动闭环的心智）。
- 流鉴权：`screen-stream` 是 GET（img 标签无法带 Authorization 头），签发短时 token（HMAC(root+sid, SECRET_KEY)，10 分钟滚动）作为 query 参数；帧内容不涉密（工作区已受 workspace.read 保护），token 只防串流。

### 4.4 与聊天指令联动（runserver 意图扩展）

`orchestration.py` 的 `_handle_runserver` 扩展：

- 项目识别为 flutter/android/ios 时，「启动并预览」→ 走 `workspace_mobile.start`（自动选默认设备：偏好里记住的 > 第一个在线模拟器 > 第一个在线真机）；
- 回复文案带设备名与档位（「正在 Pixel 8 模拟器上启动（L1 镜像预览）」/「未检测到 Android SDK，已用 Flutter Web 预览（L2）」）；
- action_result 扩展 `{"kind": "mobilepreview", "deviceId": ..., "form": "flutter", "level": "L1"}`，前端收到自动切预览页签 + 拉状态（复用 devActivateKey 信号量机制）。

## 5. 数据模型

**零迁移。** 偏好与状态全走既有字段：

| 数据 | 落点 |
|---|---|
| 形态偏好（web/android/ios + 手动/自动） | conversations 表 `context` JSONB（已有 workdir 同层，加 `workbenchForm` 键） |
| 设备选择偏好 | 同上，`preferredDeviceId` 键 |
| 运行状态 | 进程内存（同 workspace_dev / workspace_terminal） |

> 若后续要做跨会话稳定（设备偏好跨对话共享），v2 再考虑 projects 表加列——本设计避免迁移。

## 6. 模块清单

### 后端（trans-once/）

| 模块 | 类型 | 职责 |
|---|---|---|
| `workspace_project.py` | 新增 | `detect_project_type` 纯函数 + 设备发现封装（`flutter devices` / `adb devices` 解析，argv 白名单、超时 5s、无工具链返回空） |
| `workspace_mobile.py` | 新增 | 移动预览进程托管：start/stop/status（仿 workspace_dev 注册表）、`flutter pub get` 自动闭环、MJPEG 帧泵（screencap 循环线程，环形缓冲 30 帧） |
| `routers/workspace.py` | 修改 | 新端点：project-type / devices / preview start/stop/status / screen-stream |
| `orchestration.py` | 修改 | runserver 意图接移动链路；action_result 增 mobilepreview kind |
| `main.py` | 修改 | shutdown 时 `workspace_mobile.stop_all()`（对齐 workspace_dev） |

### 前端（trans-once-web-ui/src/）

| 模块 | 类型 | 职责 |
|--- |
| `types.ts` | 修改 | ProjectType / DeviceInfo / MobilePreviewStatus 类型 |
| `services/api.ts` | 修改 | workspace 节新增 projectType/devices/previewStart/previewStop/previewStatus/streamUrl |
| `components/workbench/FormSwitcher.tsx` | 新增 | 工作台形态切换器（Web/Android/iOS，识别结果小字标注，手动覆盖入口） |
| `components/workbench/MobilePreview.tsx` | 新增 | 移动预览面板：设备下拉 + 档位徽标 + MJPEG 画面 + 启动/停止/日志；L2/L3 降级渲染复用现有 iframe 直连样式 |
| `views/LocalWorkbench.tsx` | 修改 | 挂形态切换器；tab 列表按形态渲染（预览 → MobilePreview）；持久化偏好 |

## 7. 安全与权限

- 新端点全部先 `load_tenant_context(user, tenant_id, "workspace.read"|"workspace.write")`。
- `workspace_project` / `workspace_mobile` 的所有 subprocess 调用：argv 列表白名单命令（`flutter` / `adb` / `gradlew` / `xcodebuild`），禁 `shell=True`，`cwd` 锚定 `resolve_local_workdir` 白名单根，`timeout` 短超时（设备发现 5s、帧泵单帧 10s）。
- 流 token：HMAC-SHA256(ROOT+SALT, SECRET_KEY)，10 分钟过期，仅 screen-stream 端点校验；不加租户 cookie 鉴权（img 标签限制），但流内容为本地工作区屏幕镜像，与终端权限同级。
- 活动日志：`workspace.mobile_preview_started` / `workspace.mobile_preview_stopped`（含 deviceId、form、level）。
- 不跨租户复用设备会话：进程注册表键含 tid（与 workspace_dev 同模式，key = tid + root）。

## 8. 测试与验证计划

离线测试（`trans-once/tests/mobile_flow.py`，仿 workspace_flow 的 check 计数风格）：

- `detect_project_type` 全表：pubspec+flutter 段 / gradlew / xcodeproj / package.json-expo / package.json-vite / 空目录 → 各 form 与证据。
- 设备解析纯函数：flutter devices / adb devices 输出样例（含 transport-id 对齐、离线设备过滤、无工具链）→ 去重合并结果。
- 进程托管：monkeypatch subprocess（跑假 flutter 命令）→ start 幂等 / stop 可停 / 依赖缺口触发 pub get（模拟 `.dart_tool` 缺失）。
- 帧泵：环形缓冲上限、慢消费者丢帧不堆积、停止即断流。
- 流 token：过期/篡改 → 401；有效 → 200 且 content-type `multipart/x-mixed-replace`。

冒烟（`smoke.py` 新节 `SMOKE_ONLY=mobile`，无工具链时整节 SKIP）：

- project-type 对空目录返回 web；devices 端点 200；preview start→status running→stop 全链路（宿主机有 flutter 时跑真链路）。

前端：

- `npm run lint` + `npm run build`；手测：Flutter 项目目录 → 形态自动切 Android/iOS、L1 镜像渲染、聊天「启动并预览」联动、形态偏好持久化。

## 9. 分期落地

| 期 | 内容 | 验收 |
|---|---|---|
| **v1（本设计）** | 形态切换 + 项目识别 + Flutter L1/L2 预览 + adb 设备列表 + 聊天联动 | Flutter 项目「启动并预览」→ 模拟器镜像可见、热重载生效（改代码帧变化） |
| v1.5 | 原生 Android（gradlew installDebug + adb screencap 镜像） | 无 flutter 的纯 gradle 项目可预览 |
| v2 | iOS 原生（xcodebuild + 模拟器 screencast）、Expo/RN、点按交互回传、WebVM 兜底 | 全栈覆盖 |

## 10. 非目标（明确不做）

- 云端构建 / 远程 CI 出包（走既有流水线模块）。
- 内置模拟器镜像分发、AVD 管理 UI（设备由宿主机自行准备，平台只发现与连接）。
- 点按/手势远程操控真机（v2 的 flutter-driver / adb input 通道）。
- Windows/Linux 宿主上的 iOS 原生预览（无 macOS 工具链就没有 iOS 原生链路，自动降 L2 Web 壳）。
- 跨租户设备池/共享。

## 11. 落地说明（2026-12-22 v1 实施记录）

与设计的差异（实现时收敛的部分）：

| 设计项 | 落地形态 | 原因 |
|---|---|---|
| MJPEG 长连接流（screen-stream 端点 + 流 token） | **长轮询帧接口**（`GET /workspace/mobile/frame-wait` + `GET /workspace/mobile/frame`），前端带认证 fetch 拉 blob URL | `<img>` 标签带不上 Authorization 头，token 方案要加一套签名端点；长轮询复用终端帧协议的心智且鉴权免费（同 get_current_user） |
| 形态偏好存 conversations.context | **localStorage**（`transonce.localworkbench.form`） | context 是后端对话资产，形态是纯前端视图偏好，落 localStorage 与侧栏折叠偏好同模式，零后端改动 |
| 原生 Android（v1.5） | 未做（按期划走） | v1 聚焦 Flutter 链路验证 |
| `workspace_mobile.py` 依赖检测 | `.dart_tool` 缺失或 pubspec.lock mtime 旧于 pubspec.yaml → `flutter pub get` 自动闭环 | 对齐 workspace_dev 的 npm install 闭环语义 |

新增模块：

- 后端：`workspace_project.py`（识别 + 设备发现）、`workspace_mobile.py`（进程托管 + 帧泵）；路由 6 个新端点（project-type / devices / mobile start/status/stop/logs/frame/frame-wait）；`orchestration.py` 的 runserver 意图自动分流移动链路（action_result `kind=mobilepreview`）；`main.py` lifespan 挂 `workspace_mobile.stop_all()`。
- 前端：`FormSwitcher.tsx`（三形态切换 + 自动识别 + 持久化）、`MobilePreview.tsx`（L1 镜像渲染 + L2 Web 壳 iframe + 设备下拉 + iPhone/Pixel 壳）；`LocalWorkbench.tsx` 集成（预览页签按形态二选一渲染，keep-alive 双组件常驻）。
- 测试：`tests/mobile_flow.py`（53 项离线检查）+ smoke 新增 `[workspace-mobile]` 节（SMOKE_FLUTTER_ROOT 可选真实链路）。
