# PCB 电气间隙和爬电距离

## 选定范围和公司规则

提供本次发布的 `.PcbDoc` 和用于判定绝缘边界的 `.SchDoc` 或同版网表。可提供同版 Gerber、钻孔、制造要求和装配条件。核对 CAD 与制造资料的版次，保留文件名、版本、SHA-256、来源以及实际采用的加工情景。审核几何可在本机运行。需要远端导出时，按 [RDP 取证](rdp.md) 取得同版证据。

默认规则是 [公司当前 Sheet2 数值目录](pcb-safety-rules.json)，来源为《05 电子电路Check模板工具-》第 2 个工作表「05-1 爬电距离和电气间隙审查表」。按销售市场、隔离方案、污染等级及绝缘条件选条款。I 列是原表工况。J 为安规限值，K 为推荐设计值。实际工作电压影响限值时，使用可追溯的 Vrms，或把用户指定电压记为有条件的设计情景。插值按原条款计算。适用性和工作电压证据不足时，按受影响条款注明具体缺口。

用原理图及板上连接确认初级、次级、PE、可接触侧和浮置中间节点。按适用条款挑选完整的网络群与局部焊盘，必要时分别检查两个范围。在 G 列原条款定义下确认诸如保险丝前、继电器高低压、Y 电容间距等端点。网络名仅用来定位，归类依据保留电路连接、位号和图页。物理器件外形、线束按压位移、实际焊锡和壳体距离使用实物或同版装配证据。

## IEC 距离参考与公司 J/K

用 [安规网络自动分域](engineering-review.md#安规网络自动分域) 初筛网络，再为每条绝缘路径确认基本或加强绝缘、适用标准、工作电压和材料。需要计算 IEC 参考值时，在量测计划 `pcbSafety.rows[]` 保留 `working_vrms`，并填写 `operating_conditions`。

| 字段 | 输入和依据 |
| --- | --- |
| `voltage_evidence`、`working_vpeak`、`peak_evidence` | 相同绝缘路径两端的工作有效值、重复工作峰值及各自的原始记录。 |
| `material_cti`、`material_evidence` | 裸露爬电路径的板材 CTI 及规格书、BOM 行或测试记录。600 起为 I，400 起为 II，175 起为 IIIa，100 起为 IIIb。 |
| `pollution_degree`、`pollution_evidence` | 取已选公司条款的污染等级，或用有来源的 1、2、3 指定 IEC 微环境等级。 |
| `iec_profile` | 缺省为 `iec_60664_1`。项目适用 IEC 60335-1 时可选 `iec_60335_1`。 |
| `conformal_coating`、`coating_evidence`、`coating_qualification` | 以涂覆文件定位实际受保护路径。填写 `true` 并提供该路径满足 `IEC 60664-3:2016 Type 1` 的资质证据，可附算受保护区 PD1 参考，并列未涂覆 PD2/PD3。 |

`iec_creepage_mm` 与 `iec_clearance_mm` 分列基本及加强绝缘。爬电按 IEC 60664-1 表 F.5 通用材料列或 IEC 60335-1 表 17 所选电压区间计算，按已覆盖的锚点做分段线性插值，适用的加强爬电为基本爬电的两倍。工作峰值间隙按 IEC 60664-1 表 F.8 非均匀电场 Case A，并计入表 F.2 的污染等级下限。加强间隙按加强后的峰值查表。超出包内数据、电压适用区间或材料分组覆盖时，对相应参考字段标明证据缺口。项目的浪涌、海拔、高频、整机和专用 Part 2 条款需按对应规范另核。[IEC 60664-1](https://webstore.iec.ch/en/publication/59671) · [IEC 60335-1](https://webstore.iec.ch/en/publication/61880) · [IEC 60664-3](https://webstore.iec.ch/en/publication/26148)

输出 `company_limit_mm`（J）、`company_recommended_mm`（K）、`iec_reference_mm`、`effective_limit_mm` 和 `effective_status`。生效限值取 J 与适用的未涂覆 IEC 参考的较大值。受保护区 PD1 单独列为参考。Sheet4 的 J/K 和公司判定沿用原有列和含义，IEC 和生效限值的判定写入行备注，并随 JSON 保留详细依据、覆盖与缺口。

## 识别实际加工槽

- 本机模型起点是 `.PcbDoc` 明确建模的 `Board Cutout` 和无镀铜孔。附加加工槽由同版制板图、制造说明、钻槽表或制造层映射确认，记录适用的图元和加工用途。GM1 等文件名用于定位图档。板框、注记、无镀铜槽、镀通槽和无镀铜孔分别识别。公司开槽宽度条款应用于已确认且适用的隔离槽。
- 先比对坐标系和同一槽在原生对象、机械层与制造输出的宽度及位置。成套证据相符时按相应工件建模。存在定义差异或供应商报告加工异常时，分别记录 CAD 设计、发布加工图档和成品检验结果。漏铣情景附到相应槽编号和最短路径，判定限定在该情景。
- 平面最近铜边用于同层电气间隙。路径完全位于连续板面时才可直接用于同面爬电。跨槽时检查绕槽路径及可能更短的其他铜边、过孔和铺铜。跨面下界与同面最短值合并时，包含需要覆盖的各方向。只有单个构造路径时可得到最短距离上界。只有下界时按已能证明的阈值判定。实际不符合可用低于限值的有效路径证实。

## 执行本地测距

随包的 [量测脚本](../scripts/pcb_geometry.py) 提供双层板量测和 [多层外层铜边间隙](#多层板外层铜边间隙)。载流温升、MLCC 板边距离和内层反焊盘初筛的输入见 [PCB 工况与制造证据](engineering-review.md#pcb-工况与制造证据)。优先使用 Codex 工作区提供的 Python，依赖为 `olefile` 和 `shapely` 2.x。解析附加加工 Gerber 还需 `gerbonara`。缺少依赖时可用 `python -m pip install --target <本次临时依赖目录> olefile "shapely>=2" gerbonara`，再将该目录加入此次 Python 的模块搜索路径。网络、加工对象和最小厚度取自本次板卡证据。

```json
{
  "minimum_board_thickness_mm": 1.4,
  "scopes": [
    {
      "id": "primary-secondary",
      "a": {"nets": ["P1", "P_RETURN"]},
      "b": {"nets": ["S_RETURN", "S1"]},
      "threshold_mm": 8.3
    }
  ]
}
```

选择器可使用精确的 `nets`、`refs`、`pads` 和 `objects`。同一侧同时指定的条件取交集。用 `[{"ref":"U2","pad":"4"}]` 选择焊盘，或用 `[{"stream":"Vias6","index":1}]` 选择零起始的原生图元。`threshold_mm` 用于安排候选搜索，公司的适用限值由规则计算器单独确定。`minimum_board_thickness_mm` 取制造要求的最小板厚，用于双层模式的跨面求证。

```text
python pcb_geometry.py --pcb board.PcbDoc --scopes scopes.json --out geometry.json
```

需要添加制造资料已确认的隔离槽时，传入 `--routing-gerber route.gbr` 并在 `mechanical_route.object_indices` 填对应图元在该 Gerber 中的零起始序号，例如 `[101, 102]`。制造资料确认某 D-code 下**全部选中图元**均为同类隔离槽时，可使用 `mechanical_route.apertures`。同时指定两个条件时取交集。`--gm1` 作为旧命令的等效参数保留。仅提供 Gerber 文件时，量测采用原生板切口和无镀铜孔。

脚本可用原生机械一层图元配准已选的加工路径。其他层或未能唯一匹配时，根据独立配准证据在 `mechanical_route.datum_matches` 提供至少两个对应点，坐标以 mm 填 `gm1_mm` 和 `pcb_mm`。厂商已确认原生机械一层某厚度的线或弧全部为所需槽、且没有附加工 Gerber 时，也可用 `mechanical_route.widths_mm` 指定该批次的确认宽度。当原生切口伸出匹配加工槽边界时，核对发布制造图档。确认制造图档为本情景的加工定义后，才使用 `mechanical_route.confirmed_routes_override_cutouts: true` 并记录依据。

回看输出中的对象数、层别、板外形、原生切口、机械层匹配、铣槽组、镀通槽和结果覆盖。检查最近点的坐标、屏障与相关端点。尚未确认制造开槽时，保留本模型的图档情景和成品证据缺口。筛查多种可能工艺时，为每个情景单独生成量测证据。没有相关匹配、未支持板型或没有覆盖到必要路径时，可用同版 AD 导出的爬电、制造文件或成品测量补充。AD 的常规 Clearance 对象规则与 Creepage Distance 规则分别使用。 [Altium 电气规则](https://www.altium.com/documentation/altium-designer/pcb/design-rule-types/electrical#creepage-distance)

### 绕槽、跨面和浮置导体取证

在双层板的 `scopes[]` 内可按需启用 `path_witnesses` 和 `floating_bridge`。以下数值和对象用于说明配置格式，实际使用同版图档或成品证据。

```json
{
  "path_witnesses": {
    "same_face": true,
    "cross_face": {
      "wall_thickness_upper_mm": 1.65,
      "thickness_evidence": "制板图 Rev A 的板厚上限",
      "allowed_boundaries": ["board_edge", "board-cutout-3"],
      "boundary_evidence": {
        "board_edge": "制板图 Rev A 确认无包边金属",
        "board-cutout-3": "钻槽表 Rev A 确认该槽未镀铜"
      }
    }
  },
  "floating_bridge": {
    "min_segment_mm": 1.0,
    "conductors": [
      {
        "id": "isolated-pad",
        "evidence": "同版 CAD 及装配图确认的浮置铜",
        "selector": {"objects": [{"stream": "Pads6", "index": 2}]}
      }
    ]
  }
}
```

- 同面路径在名义板面多边形上搜索。固定点对完整纳入可构成更短路径的反射顶点后，`endpoint_route.exact_shortest_mm` 给出定点最短值。铜皮范围的下界来自所选铜边的平面最近距，上界来自输出坐标给出的有效路径。固定锚点的证明范围见 `endpoint_route`，铜皮范围是否精确见外层 `is_exact_on_modeled_polygon`。超过 2,000 个相关顶点时保留已找到的上界并标明搜索限制。
- 自动跨面搜索在省略 `portals` 时启用。用 `allowed_boundaries` 声明已经确认的绝缘边界，用 `boundary_evidence` 记录各边界证据。可同时提供旧格式的 `portals` 并设置 `auto_boundary_search: true`。结果在 `automatic_boundary_search.best` 给出边界 ID、翻边点及两面路径。该值是逐段采样并局部细化得到的单次翻边上界。自动搜索剔除外层铜占用的边界部分。板厚上限和允许边界来自制造或实测证据。
- 浮置导体按面计算几何段。CAD 导体使用 `selector` 选定已确认浮置的对象，已确认的装配金属可用 `layer` 与 `outline_xy_mm` 提供平面投影。段长严格小于 `min_segment_mm` 才计为零，工程师按适用条款与污染等级设置阈值。结果给出直达距离、经过的浮置导体、每段扣减及有效距离。[IEC 60664-1](https://webstore.iec.ch/en/publication/107319)
- 范围文件顶层的 `include_review_candidates: true` 输出开口分类和浮铜清单。可通过 `isolation_bands` 提供原生 mm 坐标的隔离带范围。器件透气孔与安装孔排除在自动隔离槽壁搜索之外，候选安全槽须核对同版制造资料。

Sheet4 判定使用 `layers` 与 `cross_face` 的量测值和上下界。局部图可显示 `path_witnesses` 的绕槽或跨面候选并标明上界。需要将独立证据用于条款判定时，按受影响条款填写手工距离或上下界并附路径和加工依据。

## 多层板外层铜边间隙

对于能识别铜层顺序的刚性单叠构 Altium 板，使用外层模式测量指定铜对象在顶层或底层的二维边缘距离。过孔按起止层确认在哪一面有铜，并读取该面的环形外径。结果记录原生数据流、图元序号、偏移、网络和最近点。遇到未知层跨度或未支持的焊盘结构时，使用同版 Gerber、独立量测或其他合适的证据补查。

以下范围以合成图元编号说明如何选择顶层铜。运行前填写待审图档中对应的编号。板厚和铣槽使用各自对应的核查流程。

~~~json
{
  "scopes": [
    {
      "id": "example-top-via-track",
      "a": {"objects": [{"stream": "Vias6", "index": 1}]},
      "b": {"objects": [{"stream": "Tracks6", "index": 4}]}
    }
  ]
}
~~~

~~~powershell
python pcb_geometry.py --outer-clearance-only --pcb board.PcbDoc --scopes scopes.json --out geometry.json
~~~

Sheet4 仅用这份几何结果绑定明确针对同一外层和所选对象的铜边电气间隙。选择 kind 为 `clearance`，layer 为 `top`、`bottom` 或 `same-face`。内层、跨面、爬电、成品板边和加工槽条款使用对应的独立证据。适用条款缺少通过依据时保留 NG 及缺口。网络组的整体结论需选择该条款涉及的全部铜对象。

### 外层铜边合成示例

合成顶层过孔的铜外径为 0.8 mm，邻近直走线宽 0.4 mm，过孔中心到走线中心段的垂距为 1.3 mm。垂足位于该线段内，预期铜边间隙为 `1.3 − 0.8 ÷ 2 − 0.4 ÷ 2 = 0.7 mm`。对照同版 Gerber 时，先配准坐标，按实际层面的过孔铜外径和走线口径复核，并计入 Gerber 的叠加极性。

## 从测距结果生成 Sheet4

准备 `pcb-plan.json`。每行指向公司表的物理行号 `rule_row`，写明 `applicable` 的依据，补充电压、位号、加工情景和证据。示例用于在 ≤250 V 工作条件下比较加强绝缘的同一板卡。

```json
{
  "project": "示例控制板",
  "pcbSafety": {
    "scope": "控制板 V3，按确认的机械层加工图档进行名义尺寸核对",
    "market": "欧洲AC230V",
    "supply": "隔离",
    "pollution_degree": "III",
    "sources": ["同版 board.SchDoc、board.PcbDoc 与已确认的制造资料。工作工况见图页 1。"],
    "rows": [
      {
        "id": "P01",
        "rule_row": 17,
        "applicable": true,
        "working_vrms": 250,
        "boundary": "主隔离带",
        "evidence": "隔离边界和 Vrms 假定见项目审核记录。",
        "geometry": {"scope": "primary-secondary", "kind": "creepage", "layer": "all-surfaces"}
      }
    ]
  }
}
```

`geometry.kind` 可用 `creepage`、`clearance`、`outline`、`route-width`。`creepage` 的 `layer` 可选 `top`、`bottom`、`same-face`、`cross-face`、`all-surfaces`。`clearance` 和 `outline` 仅接受 `top`、`bottom`、`same-face`。`same-face` 表示选中各外层分别计算后的最小值。按走线检查板边时，`outline` 加 `"tracks_only": true`。`route-width` 可附 `gm1_object`，否则按已确认铣槽段取最窄名义宽度。表格备注写清测的是线路、原生铜边、加工宽度还是实物。

实测、AD 结果和独立推导量可直接写 `measurement_mm`，或写 `lower_bound_mm` / `upper_bound_mm`，附来源位置和证据。这样的行省略 `geometry`。只要存在有效路径小于 J，即可判 NG。证据支持 J ≤ 距离 < K 时判黄色 OK。若下界已经达到 J 且对 K 尚无足够证据，备注说明对 K 的覆盖缺口。适用条件明确不成立时用 NC。适用或适用性未知而底线证据不足时用 NG。

```text
python pcb_distance_review.py geometry.json pcb-plan.json pcb-review.json
python build-review.py --pcb-only pcb-review.json PCB距离初筛.xlsx
python pcb_distance_review.py geometry.json pcb-plan.json full-review.json --base-review review.json
python build-review.py full-review.json PCBA初筛.xlsx
```

`review.json` 是按 [工作簿数据规范](workbook.md) 完成初审的前三表数据。`--rules` 可指定获准的新一版规则 JSON。完全使用人工证据时，也可直接用 `pcb_evaluate.py` 将同结构的量测计划转换为 `pcbSafety`。生成后回读复核规则所在页及物理行、证据端点、公式和黄色 OK。工程师复核列留空。

### 加工槽对照和局部证据图

以完全相同的 PcbDoc、绝缘边界、网络选择和量测范围生成两份几何 JSON。原生场景仅使用原生板切口和无镀铜孔。加工场景要有同版制板资料确认的图元选择。将加工场景作为主量测，传入 `--native-geometry`，并在 `--route-evidence` 写清文件版次、加工要求与图元定位。对照列保留原生与加工场景的值或区间。

```text
python pcb_distance_review.py routed.json pcb-plan.json pcb-review.json --native-geometry native.json --route-evidence "制造资料、版次、页码和加工图元" --figure-pcb board.PcbDoc --figure-dir witness-png
```

生成局部图时成对传入 `--figure-pcb` 和 `--figure-dir`，并安装 `Pillow`。PcbDoc 与主量测 JSON 的 SHA-256 须一致。仅使用原生切口和无镀铜孔时，使用相同的两个出图参数即可。

有定位几何的 NG 和黄色 OK 自动出图，覆盖同层直线、绕槽折线、跨面源面与目标面、铜边至板边和有中心线的已确认槽宽。图中用青绿和琥珀标出两侧铜对象，用红线和端点标出证据路径，并标注周边器件位号、距离及其上下界口径。整板缩略图用红框标出视窗。跨面有候选翻边路径时显示两侧板面和翻边点。仅有端点或平面投影时标明定位口径，表内保留量测缺口。

`pcbSafety.figures[]` 输出 `rowId`、`path`、`source` 和 `inlineLabel`。标签优先用器件位号与引脚号，并以板外形包围框左下角为原点显示相对坐标，单位 mm。Sheet4 的位置列用单行文字和图，备注列精简记录网络、层、图元编号以及无图元编号的定位点。完整原生坐标可在 `source` 回查。[工作簿嵌图与回读](workbook.md#回读验收)

### 候选路径和人工复核清单

`pcb_geometry.py` 的 scope 可加 `"path_witnesses": {"same_face": true}`。脚本对候选端点构造位于当前模型板面内的折线路径，输出 `measurements[].path_witnesses`。该路径为给定轮廓和端点的候选上界。现有量测上下界和判定保持独立。

跨面候选可在 `path_witnesses.cross_face` 指定板壁厚度上界 `wall_thickness_upper_mm`、`thickness_evidence` 和 `portals`。每个已确认绝缘壁点含 `boundary_id`（`board_edge` 或已量测开口 ID）、原档 `xy_mm`、`insulating_wall: true` 及 `evidence`。跨面候选由两侧板面路径及该壁点路径组成，覆盖范围为指定壁点与当前模型，仍应复核真实侧壁和制造条件。

在范围 JSON 顶层设 `include_review_candidates: true` 可输出无网名铜和开孔候选。工艺孔、安装件、磁芯和浮置导体的电气作用须有同版制造或装配证据。`include_relative_coordinates: true` 在原生全局坐标旁增加以 BoardRegions 外接框左下角为参考的相对坐标。报告保留参考原点，可回算全局位置。
