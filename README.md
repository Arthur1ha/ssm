# SSM — Smart System Mesh

分布式多智能体 IoT 系统，连接 ESP32、云端管家 / 灯 / Go2 智能体与电脑 / 手机 PWA。设备通过 MQTT retained manifest/card/status 声明能力与在线状态；管理员将发现的设备加入固定空间 `main` 后，PWA 自动同步，无需手动订阅。

## 架构与使用

```mermaid
flowchart LR
    PWA[电脑 / 手机 PWA] <-->|同源 HTTP / SSE| API[FastAPI :8082]
    API <--> MQTT[Mosquitto TCP :1883]
    MQTT <--> Steward[管家编排器]
    MQTT <-->|任务 / 回执 / 传感器| ESP[ESP32]
    Steward <-->|内部 HTTP| API
    API <-->|WebRTC / 视频 / 遥测| Go2[Go2]
```

控制面统一走 MQTT，ESP32 任务走 MQTT，Go2 数据面走 HTTP/SSE。角色决策位于 `cloud/agents/{steward,lamp,go2}/`，共用 LangChain/LangGraph、文件检查点与动作账本。工具按序执行、等待真实结果；新用户目标会淘汰旧运行，结果未知时按原任务 ID 查询。

Go2 的应用侧运动执行统一在 `cloud/go2/`：相对位移、转角、导航及其探索、找物、推物调用共用 `movement.py`；持续速度控件经连接适配器重采样，与任务共用速度出口、过期停止及 `motion.py` 的速度策略和停稳阈值。原生 `StopMove` 也退役同一个速度会话；移动准备只确认通道与必要步态，不额外派发停止。输入期限与输出期限独立，重采样只能证明输出存活，不能延长用户输入资格；未显式传输出期限的速度调用同样受默认期限约束。重复停止不重发同一停止段，完成收尾可复用仍新鲜且绑定原连接、目标、运动代次和租约的真实停稳证据；取消或身份变化后重新确认。这里控制的是机身速度和动作请求，电机、足端轨迹与步态仍由机载控制器执行。执行器当前仍随 API 部署，尚未迁移到机器人或局域网主机。

文字模型输入不设置应用层 token 预算，当前运行中已观测的工具调用及回执完整成对传入模型，不按大小省略能力目录或其他回执字段。会话沿用最近完整对话与既有记忆摘要、召回筛选；教导默认提供分页索引，详情由 `list_training` 按确切 ID 读取。输出额度独立设置，检查点和动作账本保留原记录。

用户可聊天、控制设备、确认教导或启动空间活动。灯默认 `manual`，`reactive` 下结合传感器自主决策；Go2 自主模式为 `free_explore`。活动中的协作与游戏由各设备自己的 Graph 决策，用户再次介入结束活动。ESP32 硬件 tick 独立运行，当前没有离线自动控灯规则。

教导统一创建或修改独立行为与响应策略：只教动作时保存行为；约定事件响应时，策略引用本次新建或已保存行为，支持固定／条件／智能选择，也可以暂不行动。一次组合草案由管理员一次确认，所有对象校验后原子保存。行为可保存动作链或完整状态图；图中每条转换可配置内部事件、条件及动作链，明确起点与结束点，没有结束点时可持续响应新事件，等待期间不持续占用动作任务。外部响应策略引用确切行为版本并只启动整体，内部路径由当前节点、事件和条件确定；也可在白板直接启动行为。选择测试只模拟选择，不执行动作；定时规则用于启动整体行为。旧教导与草案不迁移、不重新启用。接口与执行边界见 [教导与事件](protocol/agent-card.md#教导与事件)及[响应策略与可复用行为](protocol/agent-card.md#响应策略与可复用行为)。

教导确认卡按“事件 → 选择方式 → 关联行为”展示完整约定，标明新建、更新与引用已有行为；纯行为单独展示。动作参数、条件及内部流程均从保存定义和 Card 投影，行为与响应可在资源库双向定位。编辑共享行为时会列出跟随更新的响应，删除响应保留关联行为。

灯执行契约为 `fsm_version=4`：常亮 `SET_STEADY`（可选颜色、亮度）、关灯 `TURN_OFF`、闪烁 `BLINK`。常亮省略参数恢复设备上次有效配置，全黑及亮度 0 拒绝并提示使用关灯；闪烁默认持续，明确次数才自动结束。升级需同步更新云端与 ESP32 固件，让设备重新发布 v4 retained manifest；旧 v1–v3 manifest 和旧开关／调色命令不兼容。已有教导保留原记录，能力变化后需重新确认，不能自动改写或启用。升级与固件写入按下方部署步骤进行，代码测试不代表已更新真机。

添加设备：管理员在「空间管理 → 历史设备 → 设备标签」保存未加入设备的标签，再用首页「扫码添加设备」扫描。设备标签使用 `ssm-device:v1:<device_id>:<token>`，空间网址二维码和原厂二维码不能替代。

所有用户进入固定空间 `main` 后均有管理员权限。「分享空间」可展示网址二维码或复制链接，链接不含会话或授权凭据。每台设备独立建立会话，默认有效期为 8 小时（`ADMIN_SESSION_TTL_S`）。

**部署注意**  应用入口不校验个人身份。任何能访问 `POST /api/admin/session` 的客户端均可获取管理员会话并控制已加入空间的设备。如需限制访问，请在网络或反向代理层同时保护页面和 API。

摄像头需 HTTPS（本机 localhost 可调试）及相机权限；扫码使用本地固定版本 `qr-scanner 1.4.2`，由库管理后摄选择、视频帧调度、扫描区域与定位框、原生识别及 Worker 后备解码，关闭窗口立即释放相机。模块和 Worker 包装文件保持同目录；若部署设置 CSP，需允许 `worker-src blob:`。来源、完整性校验与许可证见 [qr-scanner](app/src/utils/qr-scanner/README.md)。保存的标签 PNG 包含白色留边。

标签校验、管理员会话和 CSRF 校验通过且 MQTT 已发现该整机的 Agent Card 后才加入 `main`，前端刷新 `/api/devices` 显示；标签轮换后旧标签立即失效，重复添加不覆盖空间设置。

Go2 设备能力的「事件 → 本机感知」包含「手势识别」和「姿态识别」。手势支持握拳、张掌、食指朝上、点赞、拇指朝下、V 手势、我爱你手势；动作支持单手举起、双手举起、双臂平举、站立、下蹲，以及有连续下蹲依据的蹲后站起，统一在一个「姿态」下拉框直接选择具体姿态或蹲后站起，不另设类别选择器；蹲后站起作为完整动作，不再区分姿态／动作变化或展示原动作和新动作。手臂与身体姿态分别判断，可同时成立。首批按单人、单手交互验证；姿态识别需要相应关节可见，低机位的下蹲与坐姿区分仍须真机校准。识别只提供感知事实，响应使用管理员已确认并加载的教导及原 Go2 Graph。

这些能力使用 MediaPipe CPU 模型，与人物检测共用统一原帧入口和同一张解码图片。`GO2_PERCEPTION_IMAGE_SOURCE` 默认 `videohub`，通过官方 `GetImageSample` 获取原尺寸图片，人物/人脸、手势/姿态、教导物体观察和普通看图工具共用高清采样；配置 `video` 才显式使用视频原帧。播放仍使用原 WebRTC 视频，不由高清采样生成预览。需要标定或图像/里程计配对的导航观察继续使用原视频证据，高清图片不冒充已标定的几何观测。原帧按 0.2 秒软件目标间隔采样，取图只允许一次在途请求，各读者共用；实际频率受接口和推理耗时限制。人物／人脸、手势、姿态分为三路独立处理，共用最多两个工作线程的专用视觉线程池；每路复用模型，至多一个任务执行并只保留最新待处理帧，各路完成后分别发布，不等待其他路。人脸检测后按需异步比对身份；手势与姿态各自确认连续帧，不以另一类识别成功为前提。不新增摄像头订阅或独立频率配置。取图失败不隐式降为低清；相同图片内容保留原身份与时间，不充当第二帧动作证据。接口未提供相机曝光时间，取图请求起点作为保守时效基准并标记来源，耗时和图片年龄不会在推理结束时重新计时。手势分类、手/人体检测与关键点可见性/存在性的置信度门槛统一为 0.50，动作几何与遮挡校验仍保留；至少两个不同的新鲜帧确认一次手势/姿态，持续保持不重复触发；未知和遮挡不表示动作解除，需明确观察到其他手形/姿态后才能重新触发。断流、重连、原目标失效及迟到结果不恢复旧事件。

## 部署

需要 Python ≥3.13、uv、Mosquitto 和 `envsubst`；公网部署另行配置同源代理、HTTPS 与网络访问策略。PWA 使用 React 全局脚本，无构建步骤。

MediaPipe 依赖由 `pyproject.toml` / `uv.lock` 固定，OpenCV 统一使用 contrib headless 发行包；uv 排除 MediaPipe 默认请求的 GUI 发行包，避免重复安装 `cv2`。当前 MediaPipe Linux wheel 即使采用 CPU 推理，也需要系统提供 `libEGL.so.1` 和 `libGLESv2.so.2`。本机 Alibaba Cloud Linux 可用 `sudo yum install -y mesa-libEGL mesa-libGLES` 安装运行库，无需 GPU。首次部署或升级在项目根目录准备模型：

```bash
uv sync --locked
uv run python scripts/prepare_go2_mediapipe.py
```

准备脚本从 Google 文档链接的 LiteRT 模型仓库下载固定 revision，并校验模型大小和 SHA-256；可用 `--source google` 改从原 Google Storage 下载相同文件。已正确准备的模型重复运行会复用，已有不同内容的文件不会被覆盖。模型默认位于被 Git 忽略的 `cloud/go2/models/`，不进入运行数据目录；离线部署可复制这两个已校验的 `.task` 文件，或使用 `--directory` 下载到其他位置，再配置 `GO2_GESTURE_MODEL_PATH` / `GO2_POSE_MODEL_PATH`。服务启动不自动下载模型。`GO2_MEDIAPIPE_ENABLED` 缺省开启；运行库、模型缺失或加载失败时 Card 显示不可用原因，原有人物、人脸和物体观察仍可使用。启动服务以现有 Makefile 入口为准。

本地样本性能检查只读图片/视频，不连接设备或执行动作：

```bash
uv run python scripts/benchmark_go2_mediapipe.py --image /tmp/person.jpg --samples 30
uv run python scripts/benchmark_go2_mediapipe.py --video /tmp/actions.mp4 --samples 30
```

输出包括原 OpenCV 与追加 MediaPipe 的平均/P95 耗时、CPU 时间、RSS 和模型加载内存增量。`--negative-smoke` 仅检查空白负样本路径，不能证明人体/手势识别准确率或正样本推理性能。该工具顺序调用本地检测器，分别输出原帧采样预算和根据本地处理耗时估算的检测能力，不代表三路并发调度吞吐，不把采样间隔与推理耗时相加，也不代表真机实测。服务器性能和机器人低机位识别效果应分别验证，真实运动和视频并发延迟须另作真机验收。 排查真实教导时，登录后查看 `GET /api/go2/diagnostics/perception`，并结合 `logs/session-go2-teachings.jsonl` 的 `vision.motion`：`diagnostics` 区分未检测到手/人体、手势分数不足、关节不可用、几何未分类及连续帧待确认；响应未选择行为时记录候选不可用原因和机器狗当时身体状态。先在页面画面中确认全身（含膝、脚踝）可见，再依次站立、下蹲、站起，每步保持约 5 秒；手势另做张掌和点赞，每步同样保持。实时取图与语义日志用于本次验收，历史照片或模型替身通过不能证明真机识别有效。

灯与机器狗共用基础状态机白板：按确切起止状态组织转换，从静态拓扑选择中心并安排周边节点，复杂布局使用本地 ELK Layered。首次打开未保存布局的白板及点击“整理”时，统一预留状态节点、转换标签和正交走线空间。节点以状态名称为主，真实运行态着色，选中态单独描边，不显示“当前”角标；状态名称沿用 Card 声明且只读。转换默认显示弱边框轻量标签，内容为“事件 · 首个动作”，多步骤追加剩余数量，右侧始终保留执行三角。点击标签在其旁边展开现有完整卡片，显示事件、动作及全部参数，白板背景仅作极轻的暗化和虚化，保持内容清晰可辨；点击背景空白、按 Esc 或“收起”关闭编辑，保留选中、参数及原有视野，不重新排列。展开与选中独立，执行三角只请求执行，不自动展开卡片。节点按 20px 网格对齐，整圈边界均可连接，手动选择的连接位置随教导保存；拖动仅更新相关或受阻连线，遥测、选择及参数编辑保留布局。“适应画布”调整视野；保存过的教导优先恢复其位置。

页面按浏览器可用宽度适配：首页与设备页共用居中主体，随窗口展开至最大 1600px，对话与输入栏使用完整主体宽度，页头与输入栏对齐；电脑端（≥1024px）内边距为 24px。设备页由 `FsmDevicePage` 组合实况区、`BehaviorWorkspace` 白板和对话区，短屏会压缩实况区并调整白板和对话的高度比例。窗口缩放保留当前对话和输入草稿，手机输入栏跟随可视窗口高度，短屏白板与长弹窗可内部滚动。白板布局由前端及教导保存的布局管理；Card 继续声明状态、转换和门禁，不再提供旧图的固定坐标、分组或画布尺寸。

在项目根目录执行：

```bash
uv sync
cp -n cloud/.env.example cloud/.env
```

编辑 `cloud/.env`，配置以下项目；已有配置不要覆盖：

| 配置 | 用途 |
|---|---|
| `OPENAI_BASE_URL`、`OPENAI_API_KEY` | 兼容 OpenAI 的模型服务 |
| `TEXT_MODEL`、`VISION_MODEL` | 全系统文字与视觉模型，以服务实际支持为准 |
| `ORCHESTRATOR_MAX_TOKENS` | 管家输出额度；默认 `0`，沿用模型服务默认值；仅正整数主动限制，过小可能导致空响应 |
| `MQTT_BROKER_HOST/PORT`、`MQTT_API_*`、`MQTT_ORCHESTRATOR_*` | Broker 地址及云端专用账号 |
| `SSM_INTERNAL_SERVICE_TOKEN` | API、编排器共用的内部认证与默认 MQTT 签名来源 |
| `SSM_SESSION_SECRET` | 至少 32 字符，保持重启后的会话签名稳定 |
| `SSM_COOKIE_SECURE` | HTTPS 设 `true`，仅本机 HTTP 调试设 `false` |
| `GO2_EMAIL/PASSWORD/SERIAL`、可选 `GO2_REGION` | 使用 Go2 时自行加入 `.env`，region 默认 `cn` |

Broker 账号需在本机创建，密码与云端、边缘配置对应。首次使用 `mosquitto_passwd -c infra/broker/passwd ssm_api`，再用不带 `-c` 的命令追加 `ssm_orchestrator` 和 `esp32_desk`；已有密码文件禁止用 `-c` 覆盖。公网部署按 [acl.example](infra/broker/acl.example) 创建本机 `infra/broker/acl`，并在 [Broker 模板](infra/broker/mosquitto.conf.tmpl) 中启用 `acl_file`。当前模板仅 TCP 1883，无 TLS、无 WebSocket 9001，应限制访问来源。

前台服务分别在独立终端或 tmux 窗口运行：

```bash
make broker
make api
make orchestrator
make pwa
```

服务统一在 tmux 窗口前台运行，退出客户端后仍继续运行。在对应窗口按 Ctrl+C 正常停止。`make api` 和 `make orchestrator` 都监视 `cloud/` 下的 Python 文件及 `cloud/.env`。API 由 Uvicorn 重载，编排器等已接收的任务和同伴请求处理完再重启整个进程。两个服务的重载时间可能不同。首次从没有监视功能的旧版本升级时，需重新启动 `make orchestrator`。更新依赖后按安装步骤同步环境。

API/PWA 仅监听 `127.0.0.1:8082/8081`。同源代理应将 `/api` 转发到 API、其余路径转发到 PWA；`/api/go2/video/frames` 须用 HTTP/1.1 转发 `Upgrade` 和 `Connection: upgrade`，保留原始 Host（含端口），才能使用视频 WebSocket；仓库不负责安装或生成 nginx 配置。现有 Cloudflare 部署使用 `cloudflared tunnel run ssm`，在独立 tmux 窗口运行 `make tunnel`。

Go2 视频优先通过同源 API 协商只读 WebRTC，用原生播放器播放连续视频；机器狗仍只由后台原连接接入。播放默认输出上限为 1280 像素宽、24 帧/秒，不放大小尺寸源帧；兼容 JPEG 通路同样保留 720p，画布跟随收到图片的像素尺寸。网页转播使用服务器接收时间组织播放节奏，源时间戳保留在原帧元数据；感知保留源分辨率；原帧接收不再持续生成 JPEG，人物、手势和姿态检测共用图像数组，物体模型与身份图片按需转换。`cloud/.env.example` 的 `GO2_VIDEO_ICE_SERVERS` 配置浏览器与服务器共用的 STUN/TURN；HTTP Cloudflare Tunnel 本身不承载 WebRTC 媒体，外网部署须确保媒体候选地址或专用 TURN 可达。ICE 收集有界等待后仍提交已有候选，不因 STUN 不可达而直接放弃协商。协商期间先显示兼容画面，连续视频首帧呈现后切换。未配置可达媒体通路或协商失败时，兼容播放优先使用同源 Cookie 认证的 WebSocket JPEG 通路（可经过 HTTP Tunnel），每帧绘制后确认才取最新帧，避免积压旧画面；失败再退回 MJPEG／快照，并定期重试 WebRTC。`GO2_VIDEO_WEBRTC_ENABLED=false` 可关闭首选播放，输出预算由 `GO2_VIDEO_PLAYBACK_WIDTH/FPS` 配置。软件上限和本机回环通过不代表真机帧率或网络时延验收。

Go2 人脸身份依赖腾讯云 IAI 3.0：填写示例配置中的腾讯云凭据、region 与已有人员组 ID。管理员经 `/api/people` 登记照片，本地只存人员元数据。写入由 `SPACE_FACE_ENROLLMENT_ENABLED` 控制，兼容旧 `GO2_FACE_ENROLLMENT_ENABLED`，缺省开启；无有效服务凭据时不可写。

视觉事件统一从“看到”选择人、主人、陌生人或具体物品。仅“看到主人／陌生人”的已启用有效教导会让后台人物观察继续请求人脸比对；用户主动询问身份也可直接识别。有效比对未匹配登记人员归为陌生人，图像不合格或服务失败仍表示身份未确认。普通“看到人”和物品事件不请求后台身份比对。

## ESP32

引脚、能力与探测以 [edge/config.py](edge/config.py) 为准：灯环 GPIO25、光线 ADC GPIO34、声音 GPIO32；红外 GPIO19 已配置，接线记录为未接，以启动 `PRESENCE` 为准。灯与声音通过 `flag` 显式启用。只有智能体发布 manifest，传感器独立发布 state/event。

刷入兼容的 MicroPython，确认有 `umqtt.simple`。复制 `edge/local_config.example.py` 为 `edge/local_config.py`，填写 WiFi/MQTT；本机另装 mpremote 后上传：

```bash
cd edge
mpremote connect <端口> cp boot.py clock.py lamp_contract.py config.py local_config.py probe.py ism.py bsm.py \
  mqtt_client.py trigger_map.py agent_manifest.py main.py :
mpremote connect <端口> reset
```

串口检查校时、`[Probe]` 和 manifest 发布。灯只有 `OFF/ON/BLINKING`；点击闪烁默认持续，明确次数才有限闪烁。默认亮度与物理输出上限见 `config.py`，动作参数契约见 `edge/lamp_contract.py`。

## 运行数据与迁移

**Git 保存代码、测试、示例配置及协议；运行资产必须单独备份。** 下表是源码默认路径，环境变量覆盖时以实际路径为准。

| 路径 | 内容 |
|---|---|
| `cloud/data/{checkpoints,run_index,effects}/` | 共享 Graph 检查点、运行索引、动作账本 |
| `cloud/agents/data/training/v3/` | 当前版本行为、响应策略与组合教导草案 |
| `cloud/{esp32,go2,orchestrator}/data/` | 各设备任务、记忆、人格等 |
| `cloud/space/data/` | 活动、人员、用户目标代次 |
| `cloud/space/{space,device_codes}.json`、`cloud/space/audit.jsonl` | 空间成员、接入码、审计 |
| `cloud/.env`、`edge/local_config.py`、`infra/broker/passwd`、本机 ACL | 凭据及部署配置 |
| `logs/broker/mosquitto.db` | 当前 Broker 持久化库，**不能按普通日志清理** |

共享目录可由 `SSM_CHECKPOINT_DIR`、`SSM_RUN_INDEX_DIR`、`SSM_EFFECT_LEDGER_DIR`、`SSM_TRAINING_DIR` 覆盖；教导在覆盖根目录下使用 `v3/{space_id}/{unit_id}.json`，原版本文件保留但不读取。长期事实与偏好默认保存在 `cloud/agents/data/memory/{space_id}/{role}.json`，由 `SSM_MEMORY_DIR` 覆盖；须随其他运行资产一起备份。它们跨会话供同一角色使用，原生记忆工具保存、更正或撤回并保留来源和修订；设备执行权限仍使用原认证上下文。短期互动使用 LangGraph 会话检查点，历史经历保留各角色原事件与摘要存储，已确认教导仍是行为知识的唯一来源。设备目录可由 `ESP32_DATA_DIR`、`GO2_DATA_DIR`、`ORCHESTRATOR_DATA_DIR` 覆盖。人员目录使用 `SPACE_DATA_DIR`，目标代次使用 `SSM_USER_GOALS_DIR`。

迁移前正常结束设备活动、停服并备份，Broker 应正常退出后再复制数据库；不要依赖强制结束进程保存内存状态。保留凭据、目录权限和稳定会话密钥，核对新服务器 IP、设备 Broker 地址、代理与 Tunnel。新旧服务避免同时控制设备；验证完成后再释放旧机。仓库外的 nginx、Tunnel、Codex 用户目录等也要单独迁移。历史任务、旧教导不得当作新动作重放。

`docs/`、`output/`、`.superpowers/` 是本地过程资料，不随 Git 发布。克隆仓库不会恢复这些文件或上述运行资产。

## 开发与排查

| 位置 | 职责 |
|---|---|
| `edge/` | MicroPython 驱动、状态机、MQTT 接线 |
| `cloud/agents/` | 角色 Graph 与共享运行/教导框架 |
| `cloud/api/`、`cloud/cards/` | 会话 API、SSE、MQTT 设备卡注册表 |
| `cloud/esp32/`、`cloud/go2/`、`cloud/orchestrator/` | 服务入口和执行适配 |
| `cloud/peers/`、`cloud/space/`、`cloud/personality/` | 协作、空间、人格 |
| `app/` | 无构建 PWA，直接编辑 JSX |
| `protocol/` | MQTT、Agent Card 与标识契约 |

```bash
make ps
make logs
make trace-task ID=<session_id>
make errors
uv run python -m pytest cloud edge -o 'python_files=test_*.py *_test.py *_checks.py' -q
git diff --check
```

`make trace` 实时查看 `ssm/#` MQTT 消息，断线自动重连；通过 python-dotenv 加载 `cloud/.env` 的 Broker 地址、端口和 API 账号，账号未配置时兼容回退到 `MQTT_USER/PASSWORD`。

`make trace-task` 默认查看最新用户会话，`FOLLOW=1` 持续跟随，`ID=<session_id>` 固定某个会话。`AGENT_ID=esp32_desk_led` 或 `AGENT_ID=go2` 按执行者筛选所有会话，可配合 `FOLLOW=1` 使用；设备回执还需核对 `target_unit_id`，例如 API 接收的手动控灯回执显示为 `api device.result`。tmux 的 `session_trace` 使用最新会话视图，`esp32-log` / `go2-log` 是跨会话的设备视图，不是另外两份日志。`make tmux-windows` 在当前会话补齐统一会话、错误和 MQTT 诊断窗口；`make rotate-logs` 轮转服务文本日志，保留 Broker 持久化库。

Go2 雷达解码使用独立单线程，最多保留一个在途包和一个待处理包；普通 WebRTC 回执和定位不等待解码，地图新鲜度仍以原包接收时间计算。运动期间的 `Go2/MotionTelemetry` 与停止时的 `velocity_watchdog` 包含 `communication` 诊断：`decode_last_s/decode_max_s` 是解码耗时，`queue_age_last_s` 是待解码时间，`loop_lag_last_s` 是事件循环调度延迟，`dropped` 包含被新包替换或过期的雷达包。真机复测可分别运行同方向持续移动、按距离移动和按角度转向，记录对应会话及异常时间，用 `make trace-task ID=<session_id>` 关联停止原因；结合 `logs/api.log` 中的 `command_gap_s`、`timer_late_s`、定位和身体反馈年龄判断是调度延迟还是控制任务未续发。诊断不修改原 0.3 秒命令期限，也不能代替真机运动验收。

测试必须使用临时目录与模拟设备，不覆盖本机运行资产。前端回归见 `scripts/check_*.cjs` 的依赖说明；模拟通过不代表真机或真实模型已验收。修改约束见 [AGENTS.md](AGENTS.md)，协议见 [topics.md](protocol/topics.md)、[agent-card.md](protocol/agent-card.md)，追踪说明见 [OBSERVABILITY.md](OBSERVABILITY.md)。
