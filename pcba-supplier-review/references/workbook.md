# 生成及回读 Excel

先按 [报告规则](report.md) 审核，再准备 UTF-8 的 `review.json`。中间文件放在本次本地工作目录。前三张表包含选型、条款及 BOM 证据。`pcbSafety` 提供第 4 张表的数据，按 [PCB 距离取证和判定](pcb-distance.md) 生成。按 [PCB 图纸评审流程](pcb-drawing-review.md) 生成可选的顶层 `pcbReview` 对象。有整机及跨专业边界事项时填写可选的顶层 `systemChecks` 数组。有需向供应商或协同方收集的资料时填写可选的顶层 `missingMaterials` 数组。

## 中间数据

以下是可生成的最小示例。实际使用时写入全部已枚举的位号、条款和 BOM 原行。来源的 `coverage` 填 `complete`、`partial` 或 `unavailable`，对应完整读取、部分取得或不可读。填实际文件、页签、位置和缺口。

```json
{
  "project": "示例控制板",
  "scope": "示例板 V1.0，四份文件属于同一发布批次。",
  "sources": {
    "schematic": {"name": "Control.SchDoc", "location": "Control.SchDoc", "revision": "V1.0", "coverage": "complete", "evidence": "远程 AD 第 1 页，共 1 页。"},
    "pcb": {"name": "Control.PcbDoc", "location": "Control.PcbDoc", "revision": "V1.0", "coverage": "complete", "evidence": "远程 AD 已读取有效元器件和封装属性。"},
    "bom": {"name": "BOM.xlsx", "location": "BOM.xlsx / 控制板", "revision": "V1.0", "coverage": "complete", "evidence": "本机只读核对控制板第 6 行。"},
    "checklist": {"name": "Checklist.xlsx", "location": "Checklist.xlsx / 电源", "revision": "V1.0", "coverage": "complete", "evidence": "本机只读核对电源页第 8 行。"}
  },
  "inventory": {
    "schematicRefs": ["C1"],
    "checklistRows": ["电源!A8"],
    "bomLines": [{"line": "控制板!6", "refs": ["C1"]}]
  },
  "moduleNotes": {"5 V 电源": "去耦和耐压"},
  "schematic": [
    {
      "module": "5 V 电源", "ref": "C1", "state": "计算相符",
      "value": "100 nF, 16 V", "package": "0603", "role": "5 V 旁路",
      "calculation": "5 V ÷ 16 V = 31.25%。",
      "decision": "合适", "note": "标称工况下耐压有余量。",
      "evidence": "Control.SchDoc 第 1 页 B2 C1。PCB C1 实际封装 0603。"
    }
  ],
  "checklist": [
    {
      "location": "电源!A8", "section": "电源", "id": "2-1", "level": "强制",
      "requirement": "5 V 旁路电容耐压至少为工作电压的两倍。",
      "originalHw": null, "originalReview": null, "originalRemarks": null,
      "decision": "OK", "reason": "verified", "note": "C1 额定 16 V，工作 5 V。",
      "evidence": "Control.SchDoc 第 1 页 B2 C1。"
    }
  ],
  "comparison": [
    {
      "ref": "C1", "bomLine": "控制板!6", "bomDescription": "CAP Cer 100nF 16V 0603",
      "bomPackage": "0603", "mpn": null, "bomEvidence": "控制板!I6、L6:N6",
      "role": "主料，原行用量 1 PCS", "status": "可比字段相符",
      "note": "容值、耐压、封装代号均相符。"
    }
  ]
}
```

- `project` 和 `scope` 写项目及比对依据，尤其说明发布和变体是否对齐。`sources` 的四个键固定。`location` 可写本机路径或提交包内可回查路径，`revision` 未明时留空。可选 `sha256` 对应实际使用的文件视图。
- `inventory` 从来源独立点数，按板实例和位号消歧。`checklistRows` 使用唯一源行键，例如 `电源!A8`。BOM 原行的位号组展开到 `refs`，替代料原行分别登记。无位号料件的 `refs` 为 `[]`。部分可读时登记已观察的子集。来源完整时，清单应包含其全部可审核对象。
- `schematic` 和 `checklist` 完整覆盖各自清单。`moduleNotes` 可选，按模块名记录关注点。`value`、`package` 未知时用 `null`，并说明原因。`state` 可选。原理图 `decision` 为 `合适`、`不合适`、`待确认` 或 `不适用`，按单板拓扑、标称工况和器件应力填写。`calculation` 写可复算工况、输入、算式、单位、结果及适用额定值，或写不适用数值计算时的核对依据。可计算的稳态、分压、RC、CTR、驱动饱和度、功耗、温升及浪涌配合必须先算，裕量充分时填 `合适`。待确认、不合适和不适用须填具体 `note`。单板选型及连接成立而仍有整机前提时，在 `state` 或 `note` 写出前提及 `SYS-xx` 索引。[量化规则](report.md#1-原理图评审)
- `checklist` 保留历史字段。源中没有的字段用 `null`。`reason` 与 `decision` 配对。`verified` 对应 `OK`。`mismatch`（已见差异）、`recommendation`（建议项偏差）、`missing`（通过证据不足）对应 `NG`。`not-applicable` 仅对应 `NC`。`evidence` 写定位或明确的资料缺口。
- 原表有需要随报告保留的例图时，可选填写 `checklistFigures`。每项包含 `file`（可读 PNG／JPEG，相对于 JSON 或绝对路径）、`caption`、`evidence`（原表位置）、`widthPx` 和 `heightPx`（原图像素尺寸）。例图随第二张表的表末嵌入。只可定位时在相应条款备注写原表位置。
- `comparison` 对每个 BOM 原行 × 位号建一条，无位号件填 `ref: null` 和可读的 `item` 名，单独保留一行。每个已枚举的原理图位号也至少出现一次。单侧无 BOM 时填 `bomLine: null`，`bomEvidence` 写 BOM 搜索范围或读取缺口。有对应原理图位号时，参数和封装从 `schematic` 复用。无对应时填 `schematicEvidence`，区分已查范围和未读取的范围。关联 PCB 定位也可填入该字段。`bomDescription`、`bomPackage`、`mpn` 保留原文。`role` 标明主料、替代、预留、不贴及原行用量。`status` 和 `note` 按 [报告规则](report.md) 列明可比项、具体差异或需补的依据。
- 可选字段 `comparison[].pcbPackage`、`pcbPhysicalRef`、`pcbLogicalRef`、`threeWayStatus`、`pcbEvidence` 用于三方核对。`circuitFindings[]` 记录 `id`、`module`、`title`、`evidence`、`note`、`status`，可附 `priority` 和 `action`。`status` 取 `OK`、`NG`、`NC`。报告聚合严重度时，明细可单独提供 `priority`，没有分级依据时留空。
- Sheet4 用 `nativeMeasured`、`confirmedSlotMeasured` 和 `slotEvidence` 保留两种开槽场景。NG 和黄色 OK 可用 `pcbSafety.figures[]` 的 `rowId` 关联图片（`path`、`title`、`source`、`inlineLabel`），也可在明细行直接传 `inlineImage` 对象或文件路径，配合行级 `inlineLabel`。相对图片路径以审核 JSON 所在目录为准。Excel 的 D 列顶部显示一行定位文字，图片跟在下方。飞书对应单元格以纯 `embed-image` 显示，定位标题已印在 Sheet4 局部图的 PNG 顶部。K 列「AI备注与证据」用一到两句说明结论、偏差或动作，需要时附一行溯源，网络、端点及图元编号各记录一次。未关联的图片或显式设置 `appendix: true` 的图片保留在表尾。只有文字依据的行继续显示原位置说明。

### PCB 图纸评审

`pcbReview` 省略、为 `null` 或为 `[]` 时沿用原表序、列序和总览统计。启用此章时传对象，`scope` 为非空范围说明，`sources` 为非空来源文本数组，`rows` 为非空明细数组。可选的 `boardSummary` 为简短文本或对象，显示在第 3 行。完整证据保留在本地，给模型的上下文先提供摘要、相关编号和原图，需要时再按编号取明细。

每行前十列各对应一个非空文本字段。以下字段名区分大小写。

| 列 | 表头 | 字段及填写口径 |
| --- | --- | --- |
| A | 编号 | `id` 从 `PCBR-01` 起，后缀为至少两位 ASCII 数字，编号唯一。 |
| B | 评审维度 | `category` 按 [报告维度](report.md#5-pcb-图纸评审) 填写。 |
| C | 优先级 | `priority` 仅取 `P0`、`P1`、`P2`、`Info`。 |
| D | 检查项 | `item` 写检查对象和方法。 |
| E | 涉及位号／网络 | `target` 写位号、网络或适用范围。 |
| F | 图面定位与附图 | `location` 写板面和 mm 坐标。带图时优先用单行 `inlineLabel`。 |
| G | 规范／判据 | `standard` 写限值、单位、适用条件和出处。 |
| H | 实测几何与视觉复核结果 | `finding` 区分几何实测、估算及目视结果，未核图时说明待核范围。 |
| I | 结论 | `decision` 仅取 `OK`、`关注`、`NG`、`待确认`、`NC`。 |
| J | 整改建议与证据溯源 | `action` 写动作、原生流名及记录编号，必要时附 `SYS-xx` 或 `DOC-xx`。 |
| K | 工程师复核结论 | 保持浅黄色留空，供工程师填写。 |

以下合成片段可直接用 `--pcb-review-only` 验证无图模式。完整审核时将片段中的 `pcbReview` 对象并入原 `review.json` 顶层，保留原项目和其他章节。

```json
{
  "project": "合成板评审",
  "pcbReview": {
    "scope": "示例板，顶层铜图形与丝印的局部检查",
    "sources": ["example.PcbDoc"],
    "boardSummary": "示例双面板",
    "rows": [
      {
        "id": "PCBR-01",
        "category": "焊盘丝印与DFM",
        "priority": "P1",
        "item": "阻焊桥风险",
        "target": "U1，1 脚与 2 脚",
        "location": "顶层 (5.00, 4.00) mm",
        "standard": "示例筛查阈值为铜边间距小于 0.25 mm 时关注",
        "finding": "合成铜边间距 0.21 mm，待复核阻焊开窗。",
        "decision": "关注",
        "action": "按制造层复核成品阻焊桥。Pads6 #1、Pads6 #2。"
      }
    ]
  }
}
```

**图片绑定。** 行内用 `inlineImage` 文件路径或图片对象，可配合 `inlineLabel`。也可将以下数组写入 `pcbReview.figures`，其中 `rowId` 须匹配对应明细。图片用 PNG 或 JPEG，`path` 可写为 `file`，相对路径以传给生成器的 JSON 所在目录为准。若移动或合并片段，须相应更新图片路径。提供 `widthPx` 和 `heightPx` 时须与原图尺寸一致。

```json
[
  {"rowId": "PCBR-01", "path": "figures/detail.png", "inlineLabel": "U1 顶层 (5.00, 4.00) mm", "source": "Pads6 #1、Pads6 #2"},
  {"path": "figures/overview_top.png", "title": "顶层整板", "source": "example.PcbDoc"},
  {"path": "figures/overview_bottom.png", "title": "底层整板", "source": "example.PcbDoc", "appendix": true}
]
```

同一行保留一张局部图。直接指定的图优先，同路径的元数据合并，其他图、无 `rowId` 的整板图及 `appendix: true` 的图排在来源之后。F 列顶部显示一行定位文字，局部图在下方，行高至少 130pt。飞书发布时该单元格使用纯图片，定位标题要印在 PNG 顶部。查看原分辨率时打开整板或局部 PNG，核对板面、位号、丝印和原生记录后更新 `finding`。推荐在提供 `supports_image_detail_original` 的 GPT-6.3 Astra 环境中分批复核，保留未核对范围。

**统计与筛选。** 第 4 行的 B、D、F、H、J 分别为总数、NG、关注·待确认、OK、NC。总数使用 `COUNTA` 统计 A 列，其他使用 `COUNTIF` 统计 I 列，F4 合计「关注」和「待确认」。公式和缓存仅覆盖第 6 行至最后一条明细。第 5 行为筛选表头，冻结到 `C6`。总览的需关注行数等于 D4 加 F4，点击各行「查看」定位到对应 `PCBR-xx`，K1 的「← 返回总览」可跳回首页。

### 整机协同排查

`systemChecks` 可省略或设为 `[]`。非空数组的每个对象对应一个可独立关闭的事项，九个字段均必填。除 `relatedRefs` 为数组外，其余字段为非空白字符串。

| 字段 | 校验与填写口径 |
| --- | --- |
| `id` | 唯一编号，`SYS-` 后接至少两位数字，例如 `SYS-01`。 |
| `category` | 排查类别，例如整机安规、外接负载、接口定义、装配工艺或固件配置。 |
| `priority` | 风险级别，仅取 `P0`、`P1`、`P2`、`Info`。按该事项的实际工程后果填写。 |
| `owner` | 协同角色，例如整机安规、结构工程师、固件工程师、工艺 PE 或硬件系统。同类角色采用一致写法，便于筛选。 |
| `topic` | 事项标题，描述需确认的工况、对象或问题。 |
| `relatedRefs` | 非空位号字符串数组，每项须非空、无首尾空白且在本项中唯一。与 Sheet1 关联时按原位号精确匹配，区分大小写。可登记只存在于 PCB 或外部资料的位号。 |
| `basis` | 单板侧已核的事实、证据位置和整机侧尚缺的条件。 |
| `action` | 整机侧提供的测试、图纸、规格、配置或其他可验收的确认动作。 |
| `status` | 仅取 `待排查`、`已确认`、`不适用`。确认或不适用时在 `basis` 保留证据或依据。 |

以下数组可作为 `systemChecks` 的值。同一测试、图纸核对或确认动作覆盖多个位号时，归并为一项并列全位号。

```json
[
  {
    "id": "SYS-01",
    "category": "整机安规",
    "priority": "P1",
    "owner": "整机安规",
    "topic": "拔插残压复核",
    "relatedRefs": ["CX1", "CX2"],
    "basis": "已按电源页核对两处跨线电容的连接及标称工况。整机断电拓扑及拔插残压需用成品证据确认。",
    "action": "提供最终接线图及适用条款下的整机拔插残压测试记录。",
    "status": "待排查"
  }
]
```

在全量模式中，生成器为 `relatedRefs` 命中的 Sheet1 位号补齐缺少的事项编号，保留原有状态、备注和选型判定。填报人负责划定单板与整机边界、合并重复事项。匹配的 Sheet1 行保留可见，便于回查预留件或测试点。测试点已关联整机事项且有独立的单板风险时，要在 `schematic[].testPointHazard` 填写非空文本，说明风险及单板证据，使 Sheet1 同时保留单板风险提示与整机事项索引。

「整机协同排查」第 2 行汇总总数、待排查、已确认、不适用，第 4 行为明细表头，从 A 到 J 依次是「编号」「类别」「风险级别」「协同角色」「排查事项」「关联位号」「PCBA侧已核依据与边界缺口」「整机侧确认动作」「状态」「工程师／整机确认结论」。明细可按类别和协同角色筛选，冻结到 `A5`。长文本换行并按内容设置行高，末列以浅黄色标示并留空。

### 待补充资料清单

清单收纳需供应商或协同方提供的定制、非标或项目专属器件规格书、版本发布基线、PCB 制板资料与同版编译网表、单板实测证据，以及整机负载、安规、工艺、固件和结构资料。审图方须自行查证通用市售标准件规格书，禁止向工程师或供应商索要，也禁止列入 `missingMaterials[]`。公开检索无果且确实缺少型号或该子型号无公开资料时，仅登记具体放行品牌料号或非公开原厂版次页的请求，在 `purpose` 写明已检索的公开渠道、缺少具体厂商料号或未查得该子型号资料的情况和验收要点。[报告口径](report.md#7-待补充资料清单按需)

`missingMaterials` 可省略或设为 `[]`，两种输入均沿用现有表序和列序。非空数组的每个对象对应一项可独立交付和验收的资料，八个字段均必填。除 `relatedRefs` 为数组外，其余字段须为非空白字符串。

| 字段 | 校验与填写口径 |
| --- | --- |
| `id` | 全清单唯一。`DOC-` 后接至少两位 ASCII 数字，例如 `DOC-01`。 |
| `category` | 资料类别，例如定制器件规格、发布追溯、制造资料、固件配置、认证或测试。 |
| `priority` | 仅取 `P0`、`P1`、`P2`、`Info`，按资料缺口的工程后果填写。 |
| `provider` | 可交付资料的提供方，例如供应商、硬件系统、整机安规、工艺 PE、固件工程师或结构工程师。使用统一的名称，首尾无空白。 |
| `document` | 可交付资料的名称，写清对象和适用版本或批次。 |
| `relatedRefs` | 非空字符串数组，每项须非空、首尾无空白且在本项中唯一。可登记原理图位号、PCB 对象、外部接口或适用板号及批次范围。 |
| `purpose` | 已有证据的缺口、受影响的判断、收件后核对的参数或验收要点。 |
| `status` | 仅取 `待提供`、`已提供`、`不适用`。在关联明细留存已提供的证据位置或不适用的依据。 |

同一提供方的同一份资料共用一个 `DOC-xx` 编号，`relatedRefs` 列全关联位号和范围。不同提供方或可独立验收的资料分别立项。原明细保留缺口及 `DOC-xx`，相关整机事项仍可用 `SYS-xx` 跟踪确认动作。

 单个字段及合并显示的关联范围须符合 Excel 单元格文本容量（最多 32,767 个 UTF-16 码元）与可写字符要求。超长时按可独立验收的资料或范围拆分，并保留来源定位。

以下数组可作为 `missingMaterials` 的值。

```json
[
  {
    "id": "DOC-01",
    "category": "制造资料",
    "priority": "P1",
    "provider": "供应商",
    "document": "控制板 V1.0 同版制板图及钻槽明细",
    "relatedRefs": ["GM1", "控制板 V1.0"],
    "purpose": "核对 GM1 的加工类型、尺寸与槽位，复核受影响的 PCB 爬电路径。",
    "status": "待提供"
  }
]
```

「待补充资料清单」在可用详情表之后追加，有整机事项时排在「整机协同排查」之后。第 2 行统计总数、待提供、已提供和不适用。第 4 行从 A 到 I 依次为「编号」「类别」「优先级」「提供方」「需补充资料名称」「关联位号／范围」「补充目的与验收要点」「状态」「工程师收件核对」。按提供方等列筛选，冻结到 `A5`。末列用浅黄色标示并留空。`--dashboard` 汇总「待提供」数量并链接到清单，逐条待提供资料也按优先级列在整改明细中，按 `DOC-xx` 跳到对应行。

## 运行生成器

使用 [Python 工作簿生成器](../scripts/build-review.py)。报告含 PNG 或 JPEG 时同一环境安装 `Pillow`。以下命令在 Skill 根目录执行，替换报告路径。

```text
python -m pip install openpyxl Pillow
python scripts/build-review.py review.json 项目-原理图PCB及BOM评审.xlsx
python scripts/build-review.py --dashboard review.json 项目-带整改总览.xlsx
python scripts/build-review.py --pcb-review-only pcb-review-fragment.json 项目-PCB图纸评审.xlsx
python scripts/build-review.py --pcb-review-only --dashboard pcb-review-fragment.json 项目-PCB图纸整改总览.xlsx
```

`--dashboard` 在详情表之前添加「工程师整改总览」。顶部列出每张来源工作表的需关注行数、统计条件、跳转和合计。整改明细可跳到来源行，原理图器件行从第 7 行开始。各详情表标题行末列的「← 返回总览」可返回总览。有整机协同排查表或补件清单时，分别统计「待排查」与「待提供」。原理图评审的「不合适／待确认」计数取 Sheet1 判定。

「原理图评审」第 1 行是标题，第 2 至 4 行是来源与范围，第 5 行显示模块数、位号数和两类需关注结论的合计。第 6 行为逐器件选型表头，明细从第 7 行开始。冻结窗格固定为 `C7`，保留前 6 行和前 2 列。明细末行之后留一行，再完整显示「功能模块汇总」标题、表头、模块计数及关注点。模块计数公式引用逐器件明细的 A 列和 H 列，`A5` 公式引用底部模块汇总区。`E5` 的「↓ 模块汇总」跳到汇总标题，标题行的「↑ 返回顶部」跳到明细开头 `C7`。无器件明细时，第 7 行显示提示，第 9 行为功能模块汇总标题。「原理图Checklist」第 4 行统计总条款、OK、NG 和 NC，分组之间留出间隔。

各表的标题、表头和明细统一用 Microsoft YaHei 10pt，按内容估算换行。正文行高按 Excel 16.0 实测的每个显示行 16.5pt 计算，再加 6pt 固定留白，上限为 409pt。Checklist 的 Description 和 AI备注列宽为 80，总览的「问题或边界」列宽为 78。淡蓝灰来源和范围说明带覆盖左侧约六成列宽，目标宽度最多为 150 个字符宽单位，合并边界取整列。工程师填报列留空并用浅黄色标示。各表默认以 90% 缩放显示，打印采用横向 A4，缩放到一页宽，高度按内容分页。

完整审核可使用 `pcb_distance_review.py --base-review` 将 `pcbSafety` 加入同一 JSON，使用 `pcb_drawing_review.py --review-out` 生成图纸评审片段。三个基础详情表之后按可用数据依次追加 `pcbSafety`、`pcbReview`、`systemChecks` 及 `missingMaterials`。四项齐备并加 `--dashboard` 时输出八张表，省略 `pcbReview` 时相同输入输出七张表。

独立距离审核使用 `--pcb-only` 和 `{ "project": "项目名", "pcbSafety": {...} }` 数据。独立图纸评审使用 `--pcb-review-only` 和含 `pcbReview` 的片段，允许省略 `project`。两种独立模式互斥，均可搭配 `--dashboard`。已有 Codex Node.js 环境仍可用 `build-review.mjs` 生成其原有版式及预览。带图纸评审、整机协同排查或补件清单的报告使用 Python 生成器。

## 回读验收

1. 完整审核的表序从「原理图评审」「原理图Checklist」「原理图与BOM」「PCB爬电距离检查」起，依次核对按需追加的「PCB图纸评审」「整机协同排查」「待补充资料清单」。核对位号、Checklist 原行、BOM 原行、替代料和无位号物料与独立清单相符。独立 PCB 输出回读其单张详情表及启用的总览。
2. 抽核一个可比相符项、一个差异项以及一个预留或证据缺口。确认原值、页码、原行和结论吻合，图示封装、PCB 实际封装与 BOM 封装仍可区分。像 0603 的封装代号按文本保留。
3. 核对「原理图评审」冻结位置为 `C7`，筛选范围覆盖表头和逐器件明细，模块汇总行可见。核对 `A5` 和模块 `SUMPRODUCT` 公式的引用与缓存，以及上下跳转和总览里的器件跳转。核对「原理图Checklist」仅有 NC、NG、OK，下拉限制可用。确认 NC 有实际不适用理由，NG 备注说明性质。检查工程师列留空、冻结、筛选、换行和公式缓存。
4. 核对第四表的量测口径、J/K、原表行号、端点、黄色 OK 和工程师复核栏。对行内图，`verify_report()` 回读 D 列单行文字、图片锚点和尺寸、行高、字体、公式及 K 列追溯信息。来源不可读时在受影响的表中说明范围和补件。交付说明实际完成的远程取证、制造前提及本次局限。
5. 有图纸评审时，`verify_report()` 回读 `C6` 冻结、筛选范围、行 4 公式与缓存、明细样式、K 列留空、F 列单行标签与图片锚点、行高和表尾附图。核对五种结论合计与总数相符，抽查总览跳转及原图对应的流名、记录号、坐标与判据。飞书本地读表需无警告，确认行内图与附图数量、锚点和原始像素尺寸。
6. 有整机表时，`verify_report()` 回读整机计数、明细值、格式及 Sheet1 的事项索引。抽核共享事项的位号合并、确认结论列留空、换行、冻结和筛选。
7. 有补件清单时，`verify_report()` 回读明细值、状态公式与缓存、提供方筛选、冻结、换行和工程师收件栏。抽核 `DOC-xx` 与原明细的一致性。带整改总览时核对整机与补件的独立计数和跳转目标。选择飞书交付时按同一工作表顺序核对本地读取结果。

用户选择飞书时，先在本地任务目录完成上述生成及回读，再按 [飞书发布](feishu.md) 生成原生电子表格。
