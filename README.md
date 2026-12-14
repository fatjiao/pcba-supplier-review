# VeSync PCBA 供应商资料初筛

## PCBA 全链路硬件套件

前置设计使用 [PCBA 系统框架图生成](pcba-block-diagram/SKILL.md)。输入 Altium 原生 `.SchDoc`、设计证据 JSON 或由 Agent 整理的自然语言需求，可生成带逐脚 Pin 表的 SVG、2× PNG、可编辑 Draw.io 与 Excel。正式发布前可在本地预检飞书云文档或画板命令。供应商送审后使用 [PCBA 供应商资料初筛](pcba-supplier-review/SKILL.md) 完成原理图、PCB、BOM 及 Checklist 审核。

- 仅出图时，解压 [框架图独立包](downloads/pcba-block-diagram.zip)，将 `pcba-block-diagram/` 安装到 Agent 的 Skills 目录。包内含只读原理图引擎。
- 同时使用前置设计和供应商审核时，解压 [全链路套件](downloads/pcba-hardware-suite.zip)，将两份 Skill 目录并排安装。按供应商审核 Skill 的说明安装其额外依赖。
- 框架图需要 Python 3.10+、`Pillow`、`openpyxl`，直读原理图另需 `olefile`。从两个目录的上级运行以下命令，或调用 `$pcba-block-diagram` 描述目标和输入。 [飞书发布说明](pcba-block-diagram/references/feishu-publish.md)

```powershell
python -m pip install olefile Pillow openpyxl
python pcba-block-diagram/scripts/build_block_diagram.py --sch Control.SchDoc --out diagram-output
python pcba-block-diagram/scripts/package_suite.py
```

源码仓库里的打包命令生成两份 ZIP。

供 VeSync 电子工程师审核供应商提交的原理图、PCB 和 BOM。工程师可在 Windows 本机用具备文件访问和脚本执行能力的 Agent 发起审核，默认直接读取受支持的原生二进制 Altium `.SchDoc` 和 `.PcbDoc`。没有安装 Altium Designer（AD）或没有连接 RDP 的工程师也可以运行。报告可交付为本地 Excel 或飞书电子表格。完整审核交付四张基础表，按需追加「PCB图纸评审」「整机协同排查」和「待补充资料清单」。PCB 距离检查与图纸评审均可单独交付。

> **验证状态**　公开回归使用合成夹具，覆盖原理图子电路、PCB 开孔与距离、黄色 OK、Excel 回读及模拟飞书回读。RDP 自动取证仍待真实会话端到端验收。

## 已实测的 Agent 和模型

以下配置已实测能启动并运行本 Skill。Skill 使用 Agent 当前选择的模型。

| Agent | 实测模型 | 推理档位 |
| --- | --- | --- |
| Codex | GPT-6.3 Astra | High，已用合成板验证整板和局部图辨读 |
| Codex | GPT-6.2 Sol | Ultra |
| Antigravity | Hydrogen | Extra High |
| 电脑版豆包 | 测试时所用模型未记录 | 未记录 |

本机模型目录中 `gpt-6.3-astra` 标注 `supports_image_detail_original=true` 和 272K 上下文。视觉复核推荐先读摘要、再按问题编号看原图。看图接口支持时显式选 `detail=original`。本次验证覆盖五张合成 PNG 的辨读，工具未提供显式细节档位，原像素传输及真实工程板效果待验。[原分辨率复核流程](pcba-supplier-review/references/pcb-drawing-review.md#原分辨率视觉复核)

执行完整审核需要 Agent 能读取 Skill 和授权的本地工程文件、运行脚本，并回读报告。安装和调用方式按所用 Agent 的配置执行。

## 安装 Skill（以 Codex 为例）

1. [下载安装包](downloads/pcba-supplier-review.zip?raw=true)，解压后将完整的 [`pcba-supplier-review/`](pcba-supplier-review/) 目录复制到 Codex 的用户级技能目录，保留 `SKILL.md`、`references/` 和 `scripts/`。也可直接从仓库复制该目录。
2. 按当前 Codex 的用户级目录配置安装。Windows 上可使用 `%USERPROFILE%\.agents\skills\`，安装后应有 `%USERPROFILE%\.agents\skills\pcba-supplier-review\SKILL.md`。若公司环境已配置其他用户级技能目录，使用已配置的位置。[Codex 技能目录说明](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills)
3. 在本机工作区打开 Codex，输入 `$pcba-supplier-review` 调用。列表未出现时重启 Codex 后再查。

## 运行公开回归测试

在包含 `pcba-supplier-review/` 的目录运行以下命令。测试使用合成数据和模拟接口，可在本机离线执行。

```powershell
python -m pip install olefile shapely gerbonara openpyxl pillow
python -B -m unittest discover -s pcba-supplier-review/tests
```

## 开始一次审核

准备四类本机资料，可以一次提供提交包目录，也可以逐项提供路径。

| 输入 | 提供内容 |
| --- | --- |
| 原理图 | 全套 `.SchDoc`。有 `.PrjPcb` 时一并提供，保留工程目录结构。 |
| PCB | 对应板卡的 `.PcbDoc`。可一并提供同版制造说明、Gerber、钻孔表和板厚。 |
| BOM | 对应板卡和装配变体的物料表。如果工作簿包含多张表，指出本次正式使用的页签。 |
| Checklist | 提供适用于本次板卡的原理图 Checklist。PCB 距离检查默认用包内的公司 Sheet2 规则。 |

如需在 AD 中补充取证，可使用本机 AD，或复用公司已授权的 RDP 会话和远端 AD。远端取证需要公司允许的工作副本传输和证据回传通道。受公司保护的表格通过获准的客户端读取，供应商原件保持只读。[RDP 取证流程](pcba-supplier-review/references/rdp.md)

在 Codex 对话中可直接提交下面的格式，替换示例路径和板卡信息。

```text
$pcba-supplier-review

请对控制板 V1.2 的标准装配变体做供应商资料初筛。
原理图      D:\PCBA\ControlBoard\Design\ControlBoard.SchDoc
PCB         D:\PCBA\ControlBoard\Design\ControlBoard.PcbDoc
BOM         D:\PCBA\ControlBoard\Materials\ControlBoard_BOM.xlsx
Checklist   D:\PCBA\Standards\Schematic_Checklist.xlsx

请直接读取本机原理图和 PCB，核对 BOM 和 Checklist，
并将 Excel 报告保存到本机 D:\PCBA\ControlBoard\review-output\。
```

板号、图纸修订、BOM 版次和装配变体以发布清单或可追溯的对应关系为准。文件名或日期仅用于协助定位。若版本或变体的对应关系尚未确认，报告会保留各份资料的原始标识、影响范围及需要补充的依据。[证据和版本核对](pcba-supplier-review/references/evidence.md)

## 在本机直接读取 Altium 图档

原理图提取器保留图页结构、器件位号、参数、封装模型、引脚端点和导线图元，可复核局部连线。PCB 提取器读取图档中的器件位号、封装、焊盘及其网络。两者都保留原始记录定位，便于工程师回查。双层 PCB 的电气间隙、爬电、槽宽和板边距离使用已有的几何核查入口。[原生图档直读说明](pcba-supplier-review/references/native-altium.md) · [PCB 距离取证和使用说明](pcba-supplier-review/references/pcb-distance.md)

完整编译网表、装配变体和正式 ERC/DRC 结论需要对应的同版网表、变体资料或检查报告。图档中的局部连接可用于初筛。资料缺口写入报告并标出受影响的检查项。[证据和版本核对](pcba-supplier-review/references/evidence.md)

直接提取使用 Python 3.10 及以上和 `olefile`。在仓库根目录运行以下 PowerShell 命令，替换源文件和输出路径。多页原理图为每个 `.SchDoc` 重复传入一次 `--sch`。

```powershell
python -m pip install olefile
python pcba-supplier-review/scripts/read-altium-schematic.py --sch 'file.SchDoc' --out 'schematic.json'
python pcba-supplier-review/scripts/read-altium-pcb.py --pcb 'file.PcbDoc' --out 'pcb.json'
python pcba-supplier-review/scripts/read-altium.py --sch 'file.SchDoc' --pcb 'file.PcbDoc' --out 'design-evidence.json'
```

这些命令生成 JSON 图档证据。用 `$pcba-supplier-review` 提供原理图、PCB、BOM 和 Checklist，Skill 会按位号核对并生成所选的 Excel 或飞书报告。

## 选择报告输出

| 输出 | 在审核请求中说明 | 交付 |
| --- | --- | --- |
| 本地 Excel（默认） | 指定本地输出目录，或沿用默认的本地输出。 | `.xlsx` 工作簿。 |
| 飞书电子表格 | 指定飞书输出，可提供报告标题和目标文件夹。 | 可在飞书中打开的原生电子表格链接。 |

两种输出使用相同的审核明细和工作表顺序。飞书模式先在本机生成审核工作簿，再用应用身份生成原生电子表格。支持单板和多板工作簿，例如 3、4、7 或 12 张工作表。飞书将局部图嵌入对应的位置单元格，定位标题显示在图片顶部。工程师可直接在飞书表格中填报复核结论。

```text
$pcba-supplier-review

审核这批控制板的 SCH、PCB、BOM 和 Checklist，输出到飞书电子表格。
报告标题为「控制板 V1.2 供应商资料初筛」。返回表格链接。
```

## 接入飞书 CLI

1. 用 `lark-cli --version` 确认当前终端能调用 CLI。本流程使用过 CLI 1.0.100。已安装 Node.js 和 npm 时，可执行 `npm install -g @larksuite/cli`。使用 Windows 独立安装包时，将 `lark-cli.exe` 所在目录加入用户 PATH。[飞书 CLI 安装指南](https://open.feishu.cn/document/no_class/mcp-archive/feishu-cli-installation-guide.md) · [官方下载](https://github.com/larksuite/cli/releases)
2. 使用公司批准的飞书应用。有现成配置时直接进行下一步。首次配置可执行 `lark-cli config init --new`，在飞书页面完成应用初始化。应用需要开通下列权限。按公司流程配置可用范围，并完成应用发布及必要的管理员审核。[自建应用发布与审核](https://open.feishu.cn/document/best-practices/intro-to-custom-app-review?lang=zh-CN)
3. 启用应用的机器人能力后，运行 `lark-cli api GET /open-apis/bot/v3/info --as bot`，核对当前 CLI 使用的应用机器人。

| 操作 | 应用权限 |
| --- | --- |
| 创建报告表格 | `sheets:spreadsheet:create` |
| 写入审核数据 | `sheets:spreadsheet:write_only` |
| 回读工作表结构、公式和规则 | `sheets:spreadsheet:read` |
| 按原类型回读料号和数值 | `sheets:spreadsheet:readonly`，应用已有 `sheets:spreadsheet` 时已涵盖此接口。 |

生成和核对使用 `--as bot`。默认在应用的云空间创建表格。需要团队复核时，指定已授权给应用、且复核人员有访问权限的目标文件夹。指定查看、编辑或由机器人发送链接属于单独的协作操作。使用个人账号执行任一操作前，须取得请求人的明确许可。[飞书云文档权限说明](https://open.feishu.cn/document/server-docs/docs/docs-overview?lang=zh-CN)

如单独请求机器人发送链接，应用需要 `im:message:send_as_bot` 权限，收件人须处于应用可用范围。发送返回 `230013` 时，请应用管理员在「版本管理与发布」核对并更新收件人的可用范围。配置生效后，可用机器人发送原表格链接。[机器人发送消息说明](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/create?lang=zh-CN) · [飞书应用发布说明](https://open.feishu.cn/document/client-docs/h5/development-guide/step-4)

### 从已有 Excel 生成飞书报告

已有审核工作簿时，可以直接用脚本发布。运行环境需要 Python 和 `openpyxl`。在仓库根目录运行以下 PowerShell 命令，替换工作簿路径和标题。

```powershell
python -m pip install openpyxl
python pcba-supplier-review/scripts/publish-feishu.py 'D:\PCBA\review-output\audit.xlsx' --dry-run
python pcba-supplier-review/scripts/publish-feishu.py 'D:\PCBA\review-output\audit.xlsx' --title '控制板 V1.2 供应商资料初筛'
```

`--dry-run` 在本机预检，无需访问飞书。正式生成时，可用 `--folder-token` 指定已授权的飞书文件夹，或用 `--cli` 指定 CLI 可执行文件。脚本默认在工作簿旁保存 `audit.feishu-state.json`，也可用 `--state` 指定状态文件路径。中途失败后，用同一份工作簿、标题、文件夹和状态路径继续发布。[飞书发布及回读](pcba-supplier-review/references/feishu.md)

## 单独检查 PCB 距离

输入 `$pcba-supplier-review`，提供原理图或同版网表及 `.PcbDoc` 路径，说明只生成「PCB爬电距离检查」。已知市场、污染等级、工作电压或加工条件时一并提供。双层板以原生板切口和无镀铜孔为基础量测，附加铣槽依据同版制造资料逐个确认。Skill 使用包内《05 电子电路Check模板工具-》第 2 张表的 **209 条规则**。脚本使用 Python 和 `olefile`、`shapely`，解析附加加工 Gerber 时还需 `gerbonara`。[PCB 距离取证和使用说明](pcba-supplier-review/references/pcb-distance.md)

可识别的刚性单叠构多层板支持顶层或底层指定铜对象的同层二维边到边间隙。用 `scopes.json` 指定两侧的铜对象。多层板的爬电、内层间距、跨面路径、实际板边和槽需另有对应证据。

```powershell
python pcba-supplier-review/scripts/pcb_geometry.py --outer-clearance-only --pcb 'board.PcbDoc' --scopes 'scopes.json' --out 'geometry.json'
```

核对外层铜边时，用同版 `GTL` 和 `GBL` 分别对照顶层和底层。文档提供合成范围和铜边计算示例。[多层板外层铜边间隙](pcba-supplier-review/references/pcb-distance.md#多层板外层铜边间隙)

原生 SCH 和 PCB 或同版编译网表可生成初级、次级、桥接中点及未分域的网络候选。每条量测可附有来源的工作电压、CTI、污染等级和涂覆资质，以并列查看 IEC 参考、公司 J/K 和生效限值。载流温升、MLCC 板边及内层几何另有工艺初筛入口。[工程取证工具](pcba-supplier-review/references/engineering-review.md) · [IEC 距离参考与公司 J/K](pcba-supplier-review/references/pcb-distance.md#iec-距离参考与公司-jk)

## PCB 图纸评审

以同版 `.PcbDoc` 为输入，可另给 `--design design.json` 和 `--plan plan.json`。从仓库根目录运行下列命令，使用新的输出路径。几何依赖使用 Shapely 2.x。

```powershell
python -m pip install olefile "shapely>=2" pillow openpyxl
python pcba-supplier-review/scripts/pcb_drawing_review.py --pcb board.PcbDoc --out evidence.json --summary-out summary.json --figures-dir views --render-overview --review-out pcb-review-fragment.json
python pcba-supplier-review/scripts/build-review.py --pcb-review-only --dashboard pcb-review-fragment.json drawing.xlsx
```

扫描覆盖板框和叠构、MLCC 板边方向与热距、功率走线与换层过孔、关键环路与 EMI、焊盘和丝印 DFM。第六项为整板和异常定位图的视觉复核。用原始 PNG 对照同版丝印、阻焊和装配图，将所见写回片段的 `finding`、`decision`、`action` 后再出正式报告。缺少制造依据时保留缺口。图纸筛查与安规距离的 J/K 判定分别记录。

完整审核将片段的 `pcbReview` 并入原 `review.json` 顶层，省略、`null` 和 `[]` 均保持原表序。启用全部章节与总览时共八张表。F 列行图与表尾整板图可随工作簿发布，飞书需逐格回读图片 token。[计划、判据及原图复核](pcba-supplier-review/references/pcb-drawing-review.md) · [独立表字段](pcba-supplier-review/references/workbook.md#pcb-图纸评审)

## RDP 端到端验收

在真实会话中用远程 AD 打开本批次指定的 `.SchDoc` 和 `.PcbDoc`。从两份图档定位同一代表位号并读取原理图参数及 PCB 封装，将证据回传本机并核对该位号的 BOM 原行。将证据写入本地 Excel，重新打开并核对报告中的代表位号和来源。以上步骤全部完成后才记录 RDP 端到端通过。登录和文件往返分别记录为会话及通道状态。[完整验收条件](pcba-supplier-review/references/rdp.md#真实会话端到端验收)

## 阅读报告并复核

完整审核交付一份工作簿，顺序如下。[报告格式](pcba-supplier-review/references/report.md)

| 工作表 | 查看内容 |
| --- | --- |
| 原理图评审 | 按功能模块逐器件列出用途、参数、封装、工况、计算式或核对依据。AI 选型结论与原因／备注分列。按单板图面拓扑、标称工况和器件应力判断，在备注中索引关联的整机事项。 |
| 原理图Checklist | 保留条款原文、级别和历史记录。此次审核结果填写在「AI结论」「AI备注」两列，历史结果供回查。 |
| 原理图与BOM | 按位号比对原图参数、图示封装、BOM 原描述、原厂型号和原表位置，保留主料、替代料、预留件、单侧位号及无位号物料。 |
| PCB爬电距离检查 | 分别记录电气间隙、爬电、槽宽和板边距离，保留网络、层、端点、条款、安规限值和公司推荐值。 |
| PCB图纸评审（按需） | 按工程维度查看原生量测、行内定位图、视觉复核和整改建议，工程师在 K 列填写结论。 |
| 整机协同排查（按需） | 按事项汇总关联位号、已核依据、待整机或其他专业提供的证据、协同角色和状态。确认结论列留给工程师填写。 |
| 待补充资料清单（按需） | 集中登记需供应商或协同部门补充的定制器件规格书及项目资料，按提供方、类别或状态筛选。工程师收件核对列留空。 |

本地 Excel 工作簿的标题、表头和明细统一使用 Microsoft YaHei 10 pt。使用 `--dashboard` 时，「工程师整改总览」置于首页，汇总待提供的资料行数，并按 `DOC-` 编号提供待补资料明细的跳转。省略 `missingMaterials` 或填写空数组时，工作簿沿用原有表结构。单独检查 PCB 距离时仅输出 PCB 明细和显式启用的总览。[工作簿生成及回读](pcba-supplier-review/references/workbook.md)

图面、网表和器件参数足以定量核对时，先记录工况、算式、结果、限值及裕量。适用项包括稳态应力、分压、RC、光耦 CTR、驱动饱和度、耗散功率、基于典型封装热阻估算的温升 ΔT 和结温 Tj，以及 NTC、保险丝与整流桥的浪涌储能和 I²t 配合。已有依据表明裕量充分时判「合适」。确实影响判断的缺口须指明缺少的输入、受影响的结论和需补的证据。[器件选型判定规则](pcba-supplier-review/references/report.md)

通用市售标准件的规格书由审图方先核对本地资料并自主检索公开原厂资料。查得的关键参数直接写入算式并用于核算。禁止向工程师或供应商索要这类规格书，也禁止列入「待补充资料清单」。清单收纳定制、非标或项目专属器件规格书、版本发布基线、PCB 制板资料与同版编译网表、单板实测证据，以及整机负载、安规、工艺、固件和结构资料。公开检索无果且缺少具体厂商料号或该子型号确无公开资料时，仅精确索要具体放行品牌料号或非公开原厂版次页，并在 `purpose` 说明已查渠道和缺口。[标准件查证流程](pcba-supplier-review/references/engineering-review.md#自主查证标准件规格书)

生成报告时，每项可独立验收的资料填入顶层 `missingMaterials[]`。同一提供方和同一验收要求下的重复请求合并，列全关联位号或范围。每项填写唯一 `DOC-` 编号、类别、优先级、提供方、资料名称、关联位号或范围、补充目的与验收要点、状态。提供方使用一致的角色名称，便于筛选后逐方发出补件请求。[待补充资料字段规范](pcba-supplier-review/references/workbook.md#待补充资料清单)

## 样例展示

以下是虚构的控制板 V1.2 审核记录。各表仅摘录关键字段，工程师复核列由工程师填写。

### 1. 原理图评审

用原理图和器件规格核对选型。示例计算采用图纸标称电压和阻值。

| 功能模块 | 位号与参数 | 计算或复核 | AI选型结论 | 原图定位 |
| --- | --- | --- | --- | --- |
| 3.3 V 控制接口 | `R12`，10 kΩ，0603 | 低电平时上拉电流约 `3.3 V ÷ 10 kΩ = 0.33 mA`，在示例器件可灌电流 2 mA 范围内。 | 合适 | `ControlBoard.SchDoc` 第 1 页 B2 |
| 电源滤波 | `C17`，10 µF / 6.3 V，0805 | 该电容接在 12 V 电源上，标称工作电压已超过 6.3 V 额定值。 | 不合适 | `ControlBoard.SchDoc` 第 1 页 C4 |

### 2. 原理图 Checklist

按选定 Checklist 逐条核对。报告保留原表条款及定位，并将本次判断和依据分别写入两列。

| 原表位置 | 示例条款 | AI结论 | AI备注 |
| --- | --- | --- | --- |
| `接口!A8` | 检查 I²C 上拉 | OK | 第 1 页 B2 显示 `R12`、`R15` 分别将 SCL、SDA 上拉到 3.3 V。 |
| `接口!A9` | 核对外部接口 ESD 保护 | NG | `J2` 为外部接口，现有图纸未给出保护器件及连接依据。 |
| `电源!A12` | 核对电池反接保护 | NC | 本装配变体只有市电输入，整套图纸无电池接口。 |

### 3. 原理图与 BOM

逐位号对照图纸参数、封装和 BOM 原始料描，差异可定位到原行。

| 位号 | 原理图参数与封装 | BOM 原始料描 | 原图和 BOM 定位 | AI审核结论 |
| --- | --- | --- | --- | --- |
| `R12` | 10 kΩ，0603 | `RES 10K 1% 0603` | 原图第 1 页 B2，`主板BOM!27` | 可比字段相符。阻值与封装一致。 |
| `R13` | 1 kΩ，0603 | `RES 10K 1% 0603` | 原图第 1 页 B3，`主板BOM!34` | 图表差异。原图 1 kΩ，BOM 10 kΩ。 |

### 4. PCB 爬电距离检查

本例按欧规隔离方案、污染等级 III、250 Vrms 工况计算。示例板的隔离槽以同版制造资料为准，由制板图和加工 Gerber 对应确认。`GM1` 等层文件名只用于定位图档。加工用途未确认时，按 PCB 原生板切口和无镀铜孔量测，并在备注中标出缺少的制造依据。

| 量测项目 | 网络、端点与位置 | 底线 J (mm) | 推荐值 K (mm) | 量测值 (mm) | AI结论 | AI备注与规则定位 |
| --- | --- | ---: | ---: | ---: | --- | --- |
| 初次级爬电 | 顶层 `U2-3 → U2-2`，连续板面 | 8.000 | 8.300 | 8.100 | 🟨 **OK** | 达到 J，距 K 差 0.200 mm。`J17:K17` |
| 初次级电气间隙 | 顶层 `PRI_RETURN → SEC_GND`，铜边直线跨已确认的隔离槽 | 3.500 | 3.800 | 4.200 | OK | 同层铜边间隙达到推荐值。`J16:K16` |
| 走线至板边 | 底层 `NTC1` 铜边 `X=68.480 mm`，同一 Y 处板边 `X=69.100 mm` | 0.800 | 0.800 | 0.620 | **NG** | 低于底线 0.180 mm。`J46:K46` |

🟨 对应报告中的黄色结论格。只运行此项时，可在 Codex 输入下面的请求，并替换文件路径。

```text
$pcba-supplier-review

请只做控制板 V1.2 的 PCB 距离审核，输出「PCB爬电距离检查」。
原理图   D:\PCBA\ControlBoard\Design\ControlBoard.SchDoc
PCB      D:\PCBA\ControlBoard\Design\ControlBoard.PcbDoc
制板资料 D:\PCBA\ControlBoard\Fabrication\

用包内公司 Sheet2 规则，按欧规隔离、污染等级 III 和 250 Vrms 示例工况核对。
依据同版制造资料确认加工槽，说明已确认槽对最短路径的影响。报告保存到本机 review-output。
```

### RDP 取证状态样例

登录成功但文件回传受阻时，可按下表记录已完成步骤及继续审核的范围。

| RDP 会话 | 文件通道 | 远端 AD 证据 | 本地报告 |
| --- | --- | --- | --- |
| 已登录 | 回传目录不可访问 | `R12` 的远端图档证据待回传 | 已读取本地 BOM 和同版 PDF。报告注明已查范围，RDP 端到端待验收。 |

## 判定说明

Checklist 的 AI 结论只有三种。[Checklist 判定规则](pcba-supplier-review/references/checklist.md)

- **NC** 表示条款对本次板卡、变体或审核范围明确不适用。
- **OK** 表示适用条款已有可追溯证据支持通过。
- **NG** 表示适用条款存在差异或通过所需证据不足。AI备注写明是已证实偏差、未达到建议，还是缺少关键资料或测量。

PCB 距离达到安规底线 J 但低于公司推荐值 K，标为**黄色 OK**。低于 J 或底线证据不足，记 NG 并在备注说明。工程师可按图页、位号、坐标、BOM 原行和条款复核，记录实装和加工证据。

## 图档、证据或 RDP 不可用

若本机图档无法直接读取，可以补充同版原理图 PDF、网表、PCB 导出或 DRC 报告，也可按需使用 AD 取证。需要远端取证时，报告记录受阻步骤和受影响的检查。可读的原生图档、BOM、Checklist 和同版导出件可用于各自覆盖范围内的初筛。缺少适用的公司 Checklist 时，报告标为资料预检，正式条款覆盖率记为不可计算。
