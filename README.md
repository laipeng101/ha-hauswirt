# Hauswirt for Home Assistant

将海氏烤箱、面包机和咖啡机接入 Home Assistant，在设备操作页查看状态、选择程序和调整参数。

> [!IMPORTANT]
> 登录仅支持 **中国大陆手机号**（`+86`）。请先在[海氏烘焙 App](https://sj.qq.com/appdetail/com.hauswirt.oven) 中绑定设备，同一账号可接入多台设备。

**i7 Pro 已接入实机**，其余六个型号为实验性支持。[加热保护](#加热保护)默认开启，远程加热尚未实机验证。

<!-- ha-marketplace:exclude-start -->

## 安装

在 **HACS** 或 **Marketplace** 中搜索 `Hauswirt`，打开 `laipeng101/ha-hauswirt`，安装默认稳定版。

| Home Assistant 版本 | 安装入口 | 安装后 |
| --- | --- | --- |
| 2026.11 及以上 | **设置 → Marketplace → Hauswirt → 安装** | 按提示配置或重启 |
| 2025.12.0 至 2026.10 | **侧边栏 → HACS → Hauswirt → 下载** | 重启 Home Assistant |

[![在 Home Assistant Marketplace 中打开 Hauswirt](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=laipeng101&repository=ha-hauswirt&category=integration)

<details>
<summary>搜不到 Hauswirt？检查筛选条件或从链接添加</summary>

清除搜索筛选条件。若 HACS 启用了国家筛选，选择「中国」或「全部」。如果目录尚未同步，可复制下面的仓库地址。

```text
https://github.com/laipeng101/ha-hauswirt
```

- 在 **Marketplace** 右上角选择「[从链接添加](https://www.home-assistant.io/integrations/marketplace/#custom-repositories)」，按提示连接 GitHub，粘贴地址并添加。
- 在 **HACS** 右上角菜单中选择「[自定义仓库](https://www.hacs.xyz/docs/faq/custom_repositories/)」，粘贴地址，类型选「集成」并添加。

添加后打开仓库详情，按上表安装。

</details>

<details>
<summary>手动安装</summary>

下载并解压[最新稳定版](https://github.com/laipeng101/ha-hauswirt/releases/latest)的源码，将 `custom_components/hauswirt` 文件夹复制到 Home Assistant 配置目录的 `custom_components/` 下，然后重启。

</details>

<!-- ha-marketplace:exclude-end -->

## 配置与控制

1. **添加集成**　若安装后未自动打开配置页，点击[添加 Hauswirt](https://my.home-assistant.io/redirect/config_flow_start/?domain=hauswirt)，或在 **设置 → 设备与服务 → 添加集成** 中搜索 `Hauswirt`。
2. **登录账号**　输入绑定设备的 11 位手机号，再填写收到的 4 位短信验证码。
3. **打开操作页**　在 **设置 → 设备与服务 → 设备** 中找到设备，点击设备信息区的「访问」。

更新集成后请重启 Home Assistant，已有账号会沿用原会话。仅在会话过期时重新认证。在 App 中绑定或解绑设备后，重新加载集成即可发现新设备，已解绑的设备可从 HA 设备页移除。

## 设备功能

已在 Home Assistant OS（Core 2026.11.3）上用 i7 Pro 验证短信登录、设备与实体发现、程序与食谱查询、集成重载、炉灯开关与回读，以及 14 种内置模式的温区和时长输入。其余型号使用模拟云端响应验证，i9 炉内直播待实机验证。

| App 产品 ID | 型号 | 验证状态 | 已实现的设备接口 |
| --- | --- | --- | --- |
| 5 | i7 Pro（i7 联网版） | 已接入实机，加热待验证 | 运行状态、目标温区、设定时长、倒计时、故障、炉灯、5 种手动模式、9 种预设、食谱启动、跳过预热、调整、暂停、继续、停止和完成确认 |
| 6 | i9 系列 | 实验性 | 运行状态、目标温区、设定时长、倒计时、故障、8 种程序、单独预热、跳过预热、调整、暂停、继续、停止、完成确认、追加烘烤、食谱、启动已保存的多段程序、烘焙历史和可选炉内直播。App 的部分页面也将此产品 ID 显示为 i7 Max |
| 7 | A5 | 实验性 | 运行状态、菜单、烤色、投料、时长、故障，27 种内置菜单，按菜单设置烤色、投料和预约完成时间，支持暂停、继续、停止、完成确认和追加烘烤 |
| 65 | A7 | 实验性 | 同 A5，提供 35 种内置菜单、适用菜单的档位及已保存的自定义程序槽位回读和启动 |
| 9 | C5 | 实验性 | 研磨状态、研磨时长、咖啡温度档位、浓缩和美式杯量、预浸泡、热水量、牛奶目标温度及咖啡统计 |
| 11 | C9 | 实验性 | 萃取和蒸汽状态、咖啡次数、目标温度、预浸泡、待机时间、蒸汽锅炉开关、预热定时和咖啡统计 |
| 85 | C6 Pro | 实验性 | 实测蒸汽温度、锅炉状态、咖啡次数、咖啡温度选档、蒸汽目标温度、预浸泡时长、待机时间、锅炉优先级、咖啡机电源和独立开关机定时 |

设备由账号 API 返回的产品 ID 决定。设备绑定、固件升级、云端自定义程序编辑以及 i9 历史视频导出在海氏 App 内进行。i7 和 i9 的温度传感器显示目标温度。两款烤箱的接入接口目前没有已确认的实测炉温字段。三款咖啡机的远程研磨、萃取和取热水仍缺少已确认的 App 命令。

炉灯、停止、完成确认和取消 C9 预热定时等操作取决于设备当前状态。烤箱和面包机只在 HA 先看到活跃程序、随后看到完成时发出完成事件。重新加载时读到的历史完成状态、离线后首次恢复的完成状态均不触发事件。

### 设备操作页

- 页面顶部显示运行状态、当前指标和可进行的操作。先选择程序，填写当前模式的参数，再点击独立的启动按钮。编辑启动参数只保存在当前页面，离开页面会清除草稿。原生设备页继续提供实体和自动化入口。
- **i7 和 i9** 的温区、温度步进和时长随程序变化。上下管分别设温，风炉只设后管，i9 解冻使用联动温度。发酵和果干按程序提供分段时长选项。i7 在烘烤或暂停时调整程序须填写本次时长，跳过预热时按当前程序显示参数。当前程序的草稿保存在页面内，提交时会核对设备最新上报的程序。食谱及 i9 保存的多段程序在各自区块加载和启动。
- **A5 和 A7** 选择菜单后显示支持的烤色、投料、时长、档位和预约选项。预约使用预计完成所需的分钟数，适用的 A7 菜单切换档位时会换用该档位的时长范围。A7 保存程序使用设备已有的槽位，也可在页面选择。
- **C5、C9 和 C6 Pro** 将可写参数与状态读数分开。编辑咖啡参数后，点击该参数的「保存」下发。C9 提供预热定时，C6 Pro 分别提供开机和关机定时。定时区显示设备回读的状态，点击「保存并启用定时」下发草稿。查询统计时仍可提交设备允许的关闭与取消操作。

### 加热保护

i7、i9、A5、A7、C9 和 C6 Pro 各有独立的「加热保护」。设置前沿用账号默认值，默认开启保护。只有已认证的 HA 管理员可以选择「允许加热」。保护开启时，操作页禁用启动，HA 会拦截受保护的启动、继续、调整等操作，包括自动化调用。面包机暂停与恢复共用厂商命令，因此暂停也受保护。开启保护前已发往云端的命令仍可能执行，已在运行的设备可使用相应的停止操作。

升级自使用「加热保护」开关的预览版时，保护设置会保留。之前自动化中的开关实体需改为当前的 `select` 实体。用 `select.select_option` 选择 `protected` 可开启保护。

程序操作也可在 **开发者工具 → 动作**、脚本和自动化中调用。选择支持该动作的设备或其「运行状态」实体。HA 的目标选择器也可能列出其他枚举传感器。

### 烤箱示例

```yaml
action: hauswirt.start_oven_program
target:
  entity_id: sensor.i7_operating_state
data:
  program: top_bottom
  top_temperature: 170
  bottom_temperature: 165
  duration: 25
```

温度单位为摄氏度，程序动作和烤箱设定时长传感器使用分钟，烤箱剩余时间传感器使用秒。调整时需要指定时长，未指定的目标温度从当前状态读取。i7 跳过预热时需要填写时长。i9 跳过预热会沿用正在预热的程序，时长和温区字段应留空。食谱模式需要设备上报当前烘焙记录编号。

### 查程序和历史

查询结果按「运行状态」实体组织。在脚本或自动化中调用这些查询动作时，须填写 `response_variable`。

- `hauswirt.list_programs` 的 `source: built_in` 列出目标烤箱的模式或面包机的菜单。面包机目录同时给出每个菜单的时长、预约、烤色、投料、追加时长和适用档位。启动烤箱时填入返回的 `program`。启动面包机时将返回的 `id` 填入 `hauswirt.start_bread` 的 `menu`。
- `source: recipes` 列出 i7、i9 系列、A5 和 A7 的云端食谱。i7 和 i9 系列可将返回的 `id` 用作 `hauswirt.start_recipe` 的 `recipe_id`。A5 和 A7 支持查询食谱，启动使用内置菜单或 A7 保存的槽位。
- `source: saved` 列出 i9 系列和 A7 保存的程序。i9 系列将 `id` 填入 `hauswirt.start_multi_program` 的 `multi_bake_id`。A7 将 `slot` 填入 `hauswirt.start_custom_bread` 的 `custom_slot`。
- `hauswirt.get_baking_history` 支持 i9 系列，可指定页码。
- `hauswirt.get_coffee_statistics` 支持 C5 和 C9。请选择设备或其「运行状态」实体。`month` 使用 `YYYY-MM`，仅限定使用日期 `dates`，次数 `counts` 为累计值。

炉内直播需在集成选项启用，并可选择 1080p、720p 或 480p。烘烤期间，HA 可按需使用 HLS 播放厂商提供的 RTMP 视频源。停止烘烤或卸载集成会停止 HA 播放。直播链路及 App 与 HA 同时观看行为待实机验证。

### 咖啡机设置

可写参数也显示在原生设备页的「配置」中，设备上报后才更新控件。脚本可用 `hauswirt.set_coffee_settings` 在一次设备写入中设置多个参数。普通设置等待回读时，下一次全量写入最多暂缓约 6 秒。若预热或开机定时刚启用就取消，集成会在后续写入中保留取消值。重新启用同一个定时须等设备确认，其他设置在快速回读窗口后可以继续。关闭设备和取消定时仍按各型号的状态限制处理。

C9 和 C6 Pro 的参数写入受设备的「加热保护」控制。C6 Pro 的待机设置以分钟显示，写入时转换成 App 的选档编号。C6 Pro 的关机遵循 App 的待机状态限制，蒸汽温控上下限待同型号实机确认。

C5 缺少设备回报的预浸等待时间时，集成会拒绝写入设置。C6 Pro 缺少设备回报的场景时，设置、远程开关机和定时写入均会被拒绝。仅取消 C9 预热定时时，保留设备回报的有效预约时分。时分缺失或超出范围时，取消请求会省略时分字段。

## 开发与验证

设备协议依据为海氏烘焙 Android 2.8.40。

测试覆盖 HA Core 2025.12.0（Python 3.13）和 2026.12.0（Python 3.14.2 或更高的 3.14 补丁版本）。CI 使用 Linux。HA Core 2026.12.0 的直播依赖固定使用 NumPy 2.3.2，该版本没有适用于 Python 3.15 的 wheel。

在仓库根目录运行以下命令，可以用 Docker 里的 Python 3.14 检查 HA Core 2026.12.0。容器只读挂载项目，测试环境随容器移除，宿主机只需安装 Docker。

```sh
docker run --rm \
  --mount "type=bind,source=$PWD,target=/workspace,readonly" \
  --workdir /workspace \
  --env UV_PROJECT_ENVIRONMENT=/tmp/hauswirt-venv \
  --env PYTHONDONTWRITEBYTECODE=1 \
  ghcr.io/astral-sh/uv:0.13.13-python3.14-trixie-slim sh -ec '
    uv sync --locked --group test
    uv run --no-sync ruff check --no-cache .
    uv run --no-sync ruff format --check --no-cache .
    uv run --no-sync pytest -p no:cacheprovider
  '
```

已有兼容 Python 和 uv 的开发环境也可以在本机运行以下命令。Python 3.13 的部分上游依赖在 macOS 上需要从源码编译。

```sh
uv sync --locked --group test
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync pytest
```

App 使用 HTTPS 状态快照和 MQTT 推送。本集成通过账号的 HTTPS 接口，默认每 30 秒刷新所有设备。云端受理指令或未能确认是否受理时，集成会立即在后台回读目标设备，按需在最多 6 秒内补读。实体状态以设备快照为准。直接在 App 或面板触发的变化由常规轮询发现，短于轮询间隔的状态可能漏读。

若 HA 一直显示转换待确认，例如设备始终回报蒸汽锅炉关闭，先在 App 或实机确认状态，再重新加载集成。诊断输出包含轮询状态、远程加热选项、产品 ID、设备状态和故障码。

本项目是独立实现，与 Hauswirt 无隶属关系。
