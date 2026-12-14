# PCB 图纸评审

从技能目录运行。适用于可读的单板、刚性单叠构 Altium 二进制 PcbDoc。需能核实 Board6 铜层链和 BoardRegions 轮廓。源文件只读。多叠构、柔性板、嵌板或无法确认的层链需补同版导出，单独说明未覆盖范围。安规电气间隙、爬电、J/K 判定仍按 [距离流程](pcb-distance.md) 单独交付。

## 扫描和交付

```powershell
python -m pip install olefile "shapely>=2" pillow openpyxl
python scripts/pcb_drawing_review.py --pcb board.PcbDoc --out evidence.json --review-out pcb-review-fragment.json --summary-out summary.json --figures-dir figures --render-overview
python scripts/build-review.py --pcb-review-only --dashboard pcb-review-fragment.json drawing-check.xlsx
```

可加 `--design design.json` 绑定 [原生直读](native-altium.md) 的联合或 PCB 单档证据。PCB 的摘要必须与输入原档相符。若有原理图，按源位号补充注释用于候选识别。可加 `--plan plan.json` 指定工况、范围及阈值。推荐先在临时目录加 `--no-figures` 做量测预检，再用新输出路径正式出图。该选项与图片参数互斥。默认自动为每条有坐标的 NG、关注和待确认行生成 PNG，缺省目录为证据文件名去掉扩展名后加 `-figures`。未传 `--render-overview` 时只生成局部图。已存在的同名证据或图片不会被覆盖。

- 标准输出和可选的 `--summary-out` 只给各维度、结论、诊断和图片计数。先核对数目，尤其是 `warnings`。需要查证时再读 `--out` 的 `boardSummary`、`warnings`、按行号索引的 `measurements` 与 `witnesses`。不导出全板图元坐标数组。每个可定位的量测保留 `a` 和可选 `b`，含流名、零基记录号、原生 XY 毫米坐标、层名及可得的 Data 字节偏移。制板图给出的边界使用计划索引。没有图元的资料缺口保留全板范围和查证来源。
- `--review-out` 只含顶层 `pcbReview`，包括范围、来源、概览、明细和图片索引。图片路径为本机绝对路径，移交片段时应随附图片并调整路径。完整审核把该对象合并到同一项目的 `review.json`。完成目视和工况复核后再生成正式版。独立模式不需要原理图和 Checklist。输出表名为「PCB图纸评审」，可选总览的整改清单只收 NG、关注、待确认。[工作簿字段与图片](workbook.md#pcb-图纸评审)
- 输出目录留在本地。工作簿可用 `python scripts/publish-feishu.py drawing-check.xlsx --dry-run` 离线检查。实际发布按 [飞书流程](feishu.md) 执行，核对 F 列行图及表尾原图计数与 `embed-image` 的非空 token。

## 计划示例

下面是合成示例。字段均可省略，按项目替换，删除无依据的值。位置类选择器只接受实际存在的对象。位号匹配实体或源位号，网名按原文匹配。显式列表替代该类自动候选。无制造根据时，不以 CAD 名义铜厚推定最小成品铜厚或孔壁铜厚。

```json
{
  "manufacturing": {
    "drawing": "合成制板图 A 页",
    "board_thickness_mm": 1.6,
    "cti": "示例材料表 B 页",
    "finish": "示例工艺表 A 页"
  },
  "mlcc": {"refs": ["C1", "C2"], "warn_mm": 2, "attention_mm": 3},
  "v_cuts": [{"id": "score", "xy_mm": [[0, 6], [15, 6]], "evidence": "合成拼板图"}],
  "thermal": {"hot_refs": ["Q1"], "electrolytic_refs": ["EC1"], "warn_mm": 1.5, "attention_mm": 3},
  "power_nets": {"PWR": 3},
  "minimum_copper_um": 35,
  "max_delta_t_c": 10,
  "neck_ratio": 0.6,
  "via": {"wide_mm": 1, "small_mm": 0.4, "wall_um": 20, "group_mm": 1.5},
  "loops": [{"id": "L1", "track_records": [5, 6, 7, 8], "evidence": "合成闭环选线", "max_area_mm2": 5}],
  "isolation_refs": ["PC1"],
  "isolation_bands": [{"id": "gap", "xy_mm": [[24, 15], [26, 15], [26, 16], [24, 16]],
                       "allowed_nets": ["SW"], "evidence": "合成隔离窗"}],
  "sensitive_nets": ["FB"],
  "switch_nets": ["SW"],
  "sensitive_clearance_mm": 1,
  "mask": {"warn_mm": 0.18, "attention_mm": 0.25, "covered_pad_records": []}
}
```

距离判据比较未格式化的 CAD 量测值。各组要求 `0 < warn_mm ≤ attention_mm`。以原始记录复算临界值。阈值是项目预筛设置，发布判定以适用规范和制造能力为准。计划中制造字段填同版资料的值或定位依据。已确认免分板时用 `manufacturing.v_cut` 记依据，分板线量测须给出有来源的 `v_cuts` 折线。

## 六个维度的判据和边界

单层焊盘形状无法还原时，按层记录诊断并继续检查其余可读层。先看 `warnings`，再按记录号核对受影响的范围。缺可比对象时保留「待确认」，例如只有同网焊盘、文字与焊盘分属两面、测试点没有同面配对，或隔离窗口只有焊盘而全板缺少可读走线与面铜。明确不适用的双面板内层间距仍记 NC。

### 1. 板框与叠构

以 BoardRegions 合并轮廓的 XY 包围尺寸为外形。列出 Board6 铜层数和层名、Regions6 原生切口、板内环、槽孔、NPTH 与安装孔候选。安装孔是按几何和位号分类的子集，各类计数可能重叠。机械层线条需制板图确认加工用途。检查器件焊盘和可读本体是否超出轮廓，只有坐标时只能检查锚点。对 `outside_outline` 记录越界对象和采样点到边界的距离，复核外伸连接器的结构许可。制板图、板厚、铜厚、CTI、表面处理和 V-Cut 缺项逐项列出。

### 2. 布局与热应力

- MLCC 由 C 位号配合常见贴片封装或 MLCC 字样识别。沿用焊盘与可读本体到外边及 V-Cut 的最短距。低于 2 mm 告警，低于 3 mm 关注。以双端焊盘中心轴近似长边，取与最近边段的锐角。≤15° 视为平行，≥75° 视为垂直。依本项目规则，近边平行提高优先级，垂直标为方向较优，距离告警仍保留。端子不明确时保留方向缺口。板弯风险结合实际分板受力、焊盘和器件资料复核。
- 热源由 MOSFET、桥堆、功率 IC、散热片、功率电阻和变压器等位号及描述提名。电解电容使用 EC 位号、径向或贴片电解封装线索。逐颗电解查找同面最近的热源，按可读焊盘与本体投影最短距低于 1.5 mm 告警、低于 3 mm 关注。未给本体时须核实实物外形、功耗和通风。
- 自动筛查也提名带 ≥1 A 标注的 L 位号电感。标注电流只用于提名。热距为零时另列投影交叠面积，需核对器件真实外形和高度。该项与下述占用重叠的面积阈值分别判定。
- 对复用电容焊位的电阻、跳线等，优先按唯一匹配的 SCH 数值排除明确的非 MLCC 候选，缺值时采用 PCB 注释。排除依据保留在 `boardSummary.excluded_mlcc`，显式指定的位号仍量测。
- MLCC 和电解电容的 PCB 注释或唯一匹配的 SCH 数值明确提示 NC、DNP 等不装状态时，几何告警或关注暂列待确认。量测中保留 `assembly_hint` 和 `geometry_decision`，按 BOM 和装配变体定稿。未指定分板线时图中黑线连接两端焊盘中心，红线表示至板边的量测。
- 同面不同器件的异网焊盘交叠达到较小投影 1% 时告警。本体投影达到 20% 时关注，排除屏蔽罩和散热片本体，逐对保留最大交叠。高度、实装和预留状态由装配资料确认。

### 3. 功率载流与过孔

省略 `power_nets` 时按电源、高压、地、母线及开关网名筛选。可给网名数组，或给网名到持续电流 A 的映射。未给电流时仅提供几何及可算的载流参考。逐网逐层定位 Tracks6 最窄直线段。在同层同网共端点处，窄宽比 ≤0.6 时列颈缩候选。分支和并行铜面需要复核。

使用 [既有载流估算](engineering-review.md#pcb-工况与制造证据)，按最小成品铜厚和目标温升求额定参考，默认 ΔT 为 10 °C，给定电流时反算温升。利用率 ≥90% 关注，超过 100% 告警。Vias6 只计上下两面同网直线均与该孔焊盘相交的贯通孔。孔间距 ≤1.5 mm 且两面各共用相应线段的过孔作为局部并联候选。记录每孔坐标、孔径、两面外径和最小焊环。线宽 ≥1 mm 且仅有一颗孔径 ≤0.4 mm 的过孔时关注。

自动筛网排除含独立 ADC、PWM、FG 信号段的名称，单凭末尾极性后缀不提名市电线。特殊命名用计划选网。线宽与颈缩筛查排除被同层同网单个焊盘或更宽直线完整覆盖的线段。原始最窄值和覆盖依据见 `raw_min_width_mm` 与 `covered_tracks`，过孔接触仍用全部走线。换层分组要求组内任意两孔满足距离条件，并且全组在两个面各共用至少一条线段。仅分组半径容许一个原生坐标单位的量化误差（0.00000254 mm），其余量测阈值不变。局部图同时突出组内各孔。

给出 `via.wall_um` 时，将每孔孔壁按内周长 πd 与孔铜厚度展开，套用内层单线经验式后逐孔相加。总估算低于需求或焊环非正时告警。这是瓶颈筛查的近似值，需确认孔铜、均流、走线实际分流和散热。盲埋孔、铺铜转接和通孔焊盘换层需另核。

单颗小孔触发宽线检查时，另查附近同网且双面有共同铜图元、至少一面共用面铜的邻孔，局部图用蓝圈标识。`pour_neighbours` 记录两面接触依据，这些邻孔不计入上面的并联载流估算。

### 4. 关键环路与 EMI

`loops` 的 Tracks6 零基序列须按同一外层连续闭合并有选线依据。复用 `loop-area` 求投影面积，未给上限时保留待确认。内层复用 `inner-layer-clearance`，双面板返回 `not_applicable_2_layer` 并记 NC。负片平面须以制造图核查反焊盘。

光耦、Y 电容、变压器使用本体投影或焊盘凸包，排除自身所连网络。可另给原生坐标多边形 `isolation_bands` 和允许网络。筛查非所属走线、圆弧、填充和保存的铜面，未分配且未直接接触同层有网铜的对象仅列浮铜候选。敏感网含晶振、时钟、FB、NTC 与检流线索。逐网查同层异网高压或开关铜的最短边距，接触告警，默认低于 1 mm 关注。此值仅用于 EMI 排查，跨层耦合和实际电气连通另核。

同一窗口内的同层同名网铜合并一行，按交叠并集计面积，局部图定位交叠最大的单个图元。`measurements[行号].records` 保留每个图元的端点与面积。未分配铜逐项记录。本体投影内有铜时须核对实际隔离分界。

### 5. 焊盘丝印与 DFM

同一器件同面异网焊盘的铜边距低于 0.18 mm 告警、低于 0.25 mm 关注。按器件和板面列最小值，其余候选对保留在量测中。以同版阻焊开窗扣除两侧扩展后再判定成品桥宽。可将制造图确认完全覆油的 Pads6 编号放入 `mask.covered_pad_records`。其他外层焊盘按潜在裸露处理。

用 Texts6 的顶底丝印层文字锚点匹配同面焊盘，包含自由文字。锚点命中时关注，未命中仍需看实际字形。TP 开头的位号逐器件计数，列出可读焊盘最小短径和同面异位号最小中心距。以针床规格核实可达性。

按 Components6 的 NAMEON、COMMENTON 排除明确隐藏的位号或注释，保留自由文字与可见性未知项。整板紫色标签表示文字锚点，深色辅助位号用于找件。丝印局部图标注锚点到铜边的距离。孤立的极性或脚号文字须核对原始归属，不能只按最近焊盘判断。

### 原分辨率视觉复核

第六项覆盖整板及局部证据。推荐 GPT-6.3 Astra High。已核实本地模型目录的 `supports_image_detail_original=true` 与 272K 窗口。High 档在合成双面图和三张局部图上辨读了方位、比例尺、位号、轴向和尺寸标注。此次查看器只接受路径，未独立验证原始像素传输。

1. 先读摘要和诊断。直接打开 `overview_top.png` 与 `overview_bottom.png` 的源文件，长边 4096 px。两个面均为 +X 向右、+Y 向上，底面未镜像。核板框、开孔、铜皮、热源、隔离窗、回流和主要位号。查看接口支持时显式选择 `detail=original`。若仅能看到缩略图，应继续调阅局部原图。
2. 按 P0、P1 和待确认项分批打开对应行的 960 × 500 PNG。对照图顶单行标题、A/B 色标、缩略图红框、标尺和端点。用证据中的流号、层、坐标和数值复算。带图结论的依据必须能回到原始图元。
3. 结合实际丝印、阻焊、装配图和物料封装确认极性、1 脚、字形与开窗。重建图的 Pad 1 配色和文字锚点只用于定位。将目视文件、范围、发现和冲突写入 `finding` 与 `action`，据此更新 `decision`。未看或看不清时保留待确认。K 列由工程师填写。
4. 272K 窗口中按编号抽取单条证据，避免贴入整份 JSON、二进制或图片编码。以下示例在本地读取证据，仅向终端输出一条记录。

```python
import json
from pathlib import Path

audit = json.loads(Path("evidence.json").read_text(encoding="utf-8"))
key = "PCBR-04"
row = next(r for r in audit["pcbReview"]["rows"] if r["id"] == key)
print(row, audit["measurements"][key], audit["witnesses"].get(key))
```
