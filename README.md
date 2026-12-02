# Hauswirt for Home Assistant

海氏烘焙 Home Assistant 自定义集成。使用 App 账号发现已经绑定的家电，同一账号可以接入多台设备。

当前处于 `0.1.0` 预览验证阶段，协议依据为海氏烘焙 Android 2.8.40。i7 联网版（产品 ID 5，实机显示为 i7 Pro）已在 Home Assistant OS 2026.11.3 验证短信登录、设备与实体发现、炉灯开关和状态回读、内置程序与云端食谱查询，以及集成重载后的恢复。其他型号和 i9 炉内直播已用模拟云端响应验证，实机行为及加热操作仍待验证。[App 分发页](https://sj.qq.com/appdetail/com.hauswirt.oven)

## 设备功能

| App 产品 ID | 型号 | 已实现的设备接口 |
| --- | --- | --- |
| 5 | i7 联网版 | 运行状态、目标温区、设定时长、倒计时、故障、炉灯、5 种手动模式、9 种预设、食谱启动、跳过预热、调整、暂停、继续、停止和完成确认 |
| 6 | i9 系列 | 运行状态、目标温区、设定时长、倒计时、故障、8 种程序、单独预热、跳过预热、调整、暂停、继续、停止、完成确认、追加烘烤、食谱、启动已保存的多段程序、烘焙历史和可选炉内直播。App 的部分页面也将此产品 ID 显示为 i7 Max |
| 7 | A5 | 运行状态、菜单、烤色、投料、时长、故障，27 种内置菜单，按菜单设置烤色、投料和预约完成时间，支持暂停、继续、停止、完成确认和追加烘烤 |
| 65 | A7 | 同 A5，提供 35 种内置菜单、适用菜单的档位及已保存的自定义程序槽位回读和启动 |
| 9 | C5 | 研磨状态、研磨时长、咖啡温度档位、浓缩和美式杯量、预浸泡、热水量、牛奶目标温度及咖啡统计 |
| 11 | C9 | 萃取和蒸汽状态、咖啡次数、目标温度、预浸泡、待机时间、蒸汽锅炉开关、预热定时和咖啡统计 |
| 85 | C6 Pro | 实测蒸汽温度、锅炉状态、咖啡次数、咖啡温度选档、蒸汽目标温度、预浸泡时长、待机时间、锅炉优先级、咖啡机电源和独立开关机定时 |

设备由账号 API 返回的产品 ID 决定。设备绑定、固件升级、云端自定义程序编辑以及 i9 历史视频导出在海氏 App 内进行。i7 和 i9 的温度传感器显示目标温度。两款烤箱的接入接口目前没有已确认的实测炉温字段。三款咖啡机的远程研磨、萃取和取热水仍缺少已确认的 App 命令。

<!-- ha-marketplace:exclude-start -->

## 安装

最低版本为 Home Assistant 2025.12.0。

- **本地开发**。把本项目的 `custom_components/hauswirt` 目录复制到 Home Assistant 配置目录下的 `custom_components/`，再重启 Home Assistant。
- **GitHub 仓库公开后**。Home Assistant 2026.11 起，在 **设置 → Marketplace → 从链接添加** 中输入仓库地址。按提示连接 GitHub，再从仓库页面选择安装。更早版本使用 **HACS → 自定义仓库 → 集成** 添加仓库，下载后重启。[Marketplace 自定义仓库](https://www.home-assistant.io/integrations/marketplace/#custom-repositories) · [HACS 自定义仓库](https://www.hacs.xyz/docs/faq/custom_repositories/)

<!-- ha-marketplace:exclude-end -->

## 配置与控制

1. 先用海氏烘焙 App 绑定设备。在 HA 的 **设置 → 设备与服务 → 添加集成** 中搜索 `Hauswirt`，输入相同的中国大陆手机号及 4 位短信验证码。
2. 更新或重新加载集成时，HA 继续使用已有配置条目中的海氏会话。会话过期才会发起重新认证。在 App 绑定或解绑设备后，重新加载集成。新设备会出现，已解绑的设备可以在 HA 的设备页面移除。
3. 炉灯、停止、完成确认和取消 C9 预热定时可直接使用。在集成选项打开「允许可能启动加热的操作」后，可使用启动、恢复、程序调整和相应定时。面包机的暂停与恢复共用厂商命令，因此也受该选项控制。
4. 烤箱和面包机的完成事件只在 HA 先看到活跃程序，随后看到完成时发出。重新加载时读到的历史完成状态、离线后首次恢复的完成状态均不触发事件。

程序操作在 **开发者工具 → 动作**、脚本和自动化中使用。选择支持该动作的设备或其「运行状态」实体。HA 的目标选择器也可能列出其他枚举传感器。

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

可写参数显示在对应设备的「配置」中，设备上报后才更新控件。脚本可用 `hauswirt.set_coffee_settings` 在一次设备写入中设置多个参数。普通设置等待回读时，下一次全量写入最多暂缓约 6 秒。若预热或开机定时刚启用就取消，集成会在后续写入中保留取消值。重新启用同一个定时须等设备确认，其他设置在快速回读窗口后可以继续。关闭设备和取消定时仍按各型号的状态限制处理。

C9 和 C6 Pro 的参数写入受「允许可能启动加热的操作」控制。C6 Pro 的待机设置以分钟显示，写入时转换成 App 的选档编号。C6 Pro 的关机遵循 App 的待机状态限制，蒸汽温控上下限待同型号实机确认。

## 开发与验证

```sh
uv sync --locked --group test
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync pytest
```

测试依赖按 Python 版本选择 HA Core 2025.12.0（Python 3.13）和 2026.11.3（Python 3.14.2 或更高的补丁版本）。CI 使用 Linux，Python 3.13 的部分上游依赖在 macOS 上需要从源码编译。

App 使用 HTTPS 状态快照和 MQTT 推送。本集成通过账号的 HTTPS 接口，默认每 30 秒刷新所有设备。云端受理指令或未能确认是否受理时，集成会立即在后台回读目标设备，按需在最多 6 秒内补读。实体状态以设备快照为准。直接在 App 或面板触发的变化由常规轮询发现，短于轮询间隔的状态可能漏读。

若 HA 一直显示转换待确认，例如设备始终回报蒸汽锅炉关闭，先在 App 或实机确认状态，再重新加载集成。诊断输出包含轮询状态、远程加热选项、产品 ID、设备状态和故障码。

本项目是独立实现，与 Hauswirt 无隶属关系。
