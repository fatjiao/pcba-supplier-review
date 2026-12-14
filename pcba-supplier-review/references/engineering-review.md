# 工程审核取证工具

以下命令在 Skill 根目录执行。原件和中间证据留在本机，输出使用新文件名。

| 反馈编号 | 取证入口 |
| --- | --- |
| FB-04 | [保护 BOM 归一化与规格原文](#保护-bom-与规格原文)，含替代料、无位号原行和阻容升规条件。 |
| FB-09 | [图面支路与算式](#提取支路与计算证据)，含 X 电容泄放、RCD、继电器单故障共因和联锁旁路。 |
| FB-15 | [原生 SCH ↔ PCB 端点核对与编译网表](#三方核对与编译网表)，含网名别名、分裂、合并及未归网端点。 |
| FB-16、FB-17 | [相对坐标、开孔和浮置导体](pcb-distance.md#候选路径和人工复核清单)，含板框回算和局部路径复核。 |
| FB-18 | [安规网络自动分域](#安规网络自动分域)。 |
| FB-19 | [IEC 距离参考与公司 J/K](pcb-distance.md#iec-距离参考与公司-jk)。 |
| FB-20 | [PCB 工况与制造证据](#pcb-工况与制造证据)。 |
| FB-26 | [X 电容双极性泄放与 PWM 启动支路](#提取支路与计算证据)。 |

## 原理图支路、算式和图面定位

### 自主查证标准件规格书

逐位号核算通用市售标准件时，必须先核对工作区已有资料，缺少适用原厂规格书时自行检索原厂网站和公开产品资料。按实际厂商、完整料号及后缀核对封装与适用条件，将查得的关键参数和适用工况直接写入「计算条件与算式」列并代入计算，记录规格书版次和页码或表号。保护阈值、额定值、典型值和极限值按各自条件使用。

只有完成上述查证后，仍缺少影响单板判断的参数，才可因缺参判「待确认」。保留已完成的计算，在备注写明已查来源、缺失输入和影响。定制料、非标件及项目专属件的规格缺口按 `missingMaterials[]` 登记。标准件确无公开资料，或因图面及 BOM 缺具体厂商料号而无法匹配时，检索无果后仅可索要非公开原厂版次页或具体放行品牌料号，在 `purpose` 说明检索结果及相应缺口。严禁向工程师或供应商索要通用市售标准件规格书或将其列入补件清单。[待补充资料清单口径](report.md#7-待补充资料清单按需)

### 提取支路与计算证据

```text
python scripts/read-altium.py --sch design.SchDoc --pcb board.PcbDoc --out design.json
python scripts/schematic_review_evidence.py design.json --out schematic-evidence.json
```

- `components[].pins` 只含与当前 `DISPLAYMODE`、`CURRENTPARTID` 匹配的引脚，含当前显示模式下的共享脚。组件保留 `component_kind`、筛除总数 `inactive_pin_records` 及 `comment`。
- `branches` 保留原导线记录与 `id`，并提供同值的 `branch_id`。无导线时，同坐标的多引脚或引脚加网络标签、电源口、端口形成点支路，带 `xy`、空 `wire_records` 及 `connection_kind`（`point_abutment` 或 `point_label`）。无明确端点或连接点的交叉仍分属不同支路，多义引脚和标签留在 `unsettled_pins`、`ambiguous_labels`。
- `unsettled_pins` 保留 `unlocated`、`crossing`、`no_wire`，并标注 `component_kind` 和 `is_mechanical`（`COMPONENTKIND=2`）。只有同坐标有效 No ERC 的 `no_wire` 引脚归入 `no_erc_pins`，以 `no_erc_record` 回查图面标记。标记的 `ISACTIVE` 缺省或为 `T`、`true`、`1` 时有效。
- `nets` 在单页内按网络标签和电源口的相同文本合并支路。每条网络含 `net_id`、`name`、`label_names`、`power_names`、`port_names`、`branch_ids` 和 `terminals`。冲突支路单列并标记 `label_conflict`，匿名网络使用 `branch_<id>`，端口名称单列供复核。多页连接、端口层次、总线、隐藏引脚与编译变体用同版编译网表查证。
- `parallel_resistor_candidates` 按一对逻辑网列出 `refs`、`resistors`、`net_ids` 和 `net_names`，兼容的 `branch_ids` 指向首只电阻的物理支路。`series_resistor_chains` 按顺序列出器件、`internal_nets` 与 `endpoints`，中间网限定为单条无标签支路且仅有两只电阻端点。`divider_candidates` 列出 `tap_net`、`r1`、`r2`、各自对应的 `endpoints` 与 `other_tap_terminals`，抽头允许电容、测试点和 IC 引脚。`rc_candidates` 的 `parallel_rc` 列出跨相同两网的 `resistors`、`capacitors` 与 `nets`。器件条目带位号、原记录和 `comment`，候选供复核用途及工况。
- 子电路候选要求器件两端连接不同的确定网络。冲突网络和单端无标签导线继续作为图面复核证据。`summary` 汇总有位号组件、激活引脚、筛除的模式或部件引脚、导线和点支路、网络、明确命名的网络、未定引脚（按电气和机械拆分）、No ERC 引脚及各类子电路候选。
- `subcircuit_checks.xcap_discharge_checks` 在交流两线间识别纯电阻泄放和串接反并联二极管或光耦输入 LED 的泄放。双向半导体支路在 `ac_discharge_path` 中给出电阻网络、反并联位号和两极性的导通证据，并按标称总电容及各极性的固定正向压降估算 264 VAC 峰值起算 1 s 后的残压。只覆盖一种极性的支路在 `ac_semiconductor_branches` 中给出导通方向。`auxiliary_startup_paths` 记录直流辅助供电支路，已匹配的 PWM VCC 启动电阻标为 `pwm_vcc_startup_not_xcap_discharge`。复用过零检测支路时，分别复核光耦 LED 和反并联二极管开路对对应极性泄放的影响，并结合整机拔插残压实测确认。

将 `xy`、`nearby_ic` 和文件页写到报告的 `schematicLocation`、`schematicAnchor` 和 `evidence`，保留器件及引脚原记录。支路用真实标签，或使用实际连接的位号和引脚。纯测试点、明确预留和高压测试点按 [报告规则](report.md) 标注。

可加 `--calculations calc.json`，输入 JSON 数组，每项含 `kind`、`inputs`、`evidence`，可另含 `refs`。电阻热应力 `resistor` 用 `vrms_V` 和 `resistance_ohm`。无负载分压 `divider` 用 `input_V`、`top_ohm`、`bottom_ohm`。`rc` 和 `discharge` 用 `resistance_ohm`、`capacitance_F`，放电另附 `start_V`、`elapsed_s`。`parallel-resistors` 用 `resistances_ohm` 和 `vrms_V`。`pulse-average` 用已经核实的 `energy_J`、`events_per_s`。`capacitor-rating` 用口径一致的 `applied_V`、`rated_V`。脚本随结果记录公式与证据。

子电路审查在 `circuitFindings` 逐项记录边界、相关器件/引脚、取证、计算、受影响功能及整改动作。X 电容泄放须核对储能节点间两种极性各自的闭合路径。RCD 与并联支路先核对共端点。保护链路列控制电源、检测、控制输出和执行件，按项目适用的规范确认单故障场景及可接触边界。[IEC 60335-1 的范围与版次](https://webstore.iec.ch/en/publication/61880)

## 整机协同事项取证

先从图页、计算或同版规格取得单板判断所需依据，再写清整机侧缺口。单板选型和连接成立时在 Sheet1 判「合适」，将外部前提及 `SYS-xx` 编号写在「计算／复核状态」或「原因／备注」。单板自身关键缺参或已证实的电路冲突分别按「待确认」或「不合适」处理。有明确用途的测试点按其单板用途判定，可同时关联整机防护事项。按 [工作簿数据规范](workbook.md#整机协同排查) 记录 `systemChecks`。

下表位号用于合成示例。

| 例示事项与位号 | 单板侧已核依据 | 整机侧动作与协同角色 |
| --- | --- | --- |
| 拔插残压（CX1、CX2） | 定位跨线节点、板上泄放路径和两只电容的标称参数。 | 整机安规按项目适用条款提供最终接线状态和整机拔插残压实测。同一次试验覆盖的两只电容共用一个编号。 |
| 保险丝保护范围（F1） | 复核保险丝所处支路、板上额定工况及对应应力。 | 硬件系统提供整机接线与各负载保护分配，确认供电板和发热回路各由哪个保护器件覆盖。 |
| 外接发热管（J1） | 复核接口连接、标称电流依据和器件额定条件。 | 硬件系统提供实装发热管功率和最高负载工况，核对接线与限值。 |
| 对端显示板（J2） | 记录板端信号、供电、地和连接器脚序。 | 硬件系统对照显示板及线束版本核对对端插接定义。 |
| 散热装配（Q1、HS1） | 记录单板电气应力和功耗计算，定位器件与散热片。 | 工艺 PE 提供导热硅脂涂覆、绝缘件和紧固装配依据，按适用工况提交温升结果。 |
| MCU 悬空脚（U1） | 定位未连接管脚，核对器件资料允许的电气配置。 | 固件工程师提供实际固件版本、引脚上拉或弱下拉设置及复位、低功耗状态配置。配置证据相同的管脚可合并。 |
| 变压器外厂资料（T1） | 核对原理图绕组连接和可确认的单板工况。 | 整机安规核对实装料号对应的外厂规格书和认证资料，包括内部挡墙、三层绝缘线及适用条件。 |
| 高压测试点防护（TP 位号组） | 枚举各测试点的网络、电位、位置及用途。 | 结构工程师提供整机遮盖与装配图，按适用条件查可触及性。同一防护对象的位号列全后共用编号。 |
| 预留温度检测（J3、R1、C1） | 核对板上预留连接和适用装配变体。 | 硬件系统确认整机配置单、传感器选配和对应实装变体。 |

以协同方可提交的证据作为关闭条件。`basis` 同时定位已核资料及缺口，`action` 写图纸版次、待核配置、测试工况或同等明确的交付证据。对可独立关闭的事项分别编号，结合项目证据确认优先级和状态。

## 保护 BOM 与规格原文

先通过公司获准的本机客户端查看表格。允许 COM 读取的工作簿可用只读取证入口，退出时关闭取证会话。客户端拒绝读或无法提供只读对象时，记录阻塞并请资料方提供获准副本；以同版可读表继续。

```powershell
powershell -NoProfile -File scripts/read-bom-office.ps1 -Application Excel -Workbook BOM.xls -Sheet 电源板 -Out bom-cells.json
python scripts/normalize-bom.py bom-cells.json --sheet 电源板 --header-row 5 --designator-column C --role-column E --out bom-rows.json
python scripts/compare-specs.py --kind resistor --schematic '150K5%' --bom '150 kΩ 1%' --out resistor-compare.json
```

表头行号、位号列、替代料角色列按实际 BOM 填写。归一化保留物理行、原文、显示值和无位号行。规格比较支持 `resistor`、`capacitor`、`diode`、`generic`。已核实的独立属性可用 `--schematic-evidence`、`--bom-evidence` 传入，每条含 `source` 和 `description`。仅有型号或有歧义的耐压、恢复类型、认证和封装保留原文及待核原因。

普通阻容有可追溯的应用限制和封装复核时，可加 `--application-evidence`。等值且各可比规格满足用途的升规可得 Info，并写到 Sheet3。改变标称值或减弱额定能力时重新计算。安规件和有歧义的额定体系保持单独复核。

## 三方核对与编译网表

```text
python scripts/compare_pcb_connectivity.py design.json --review review.json --out review-pcb.json
```

追加 PCB 实体位号、源位号、封装、原记录和三方状态，保留 BOM 原行与既有结论。封装名称差异可能是库别名，结合可比尺寸和焊盘核对。重复或冲突位号保留所有匹配记录。

`design.json` 含 `schematic.documents` 时，脚本自动提取图页几何证据。也可加 `--sch-evidence schematic-evidence.json` 复用 `schematic_review_evidence.py` 的输出。仅提供 PCB 证据时可沿用原有调用。

`schematicPcbConnectivity.net_comparisons` 按 PCB 源位号及脚号比较端点集合，区分一对一匹配、纯网名别名、分裂、合并及缺少或多出的端点。分裂与合并可同时出现，分别读取标记和涉及的网络。`physical_ref_note` 用 PCB 实体位号追查源位号错绑和候选脚位互换。`extra_pcb_pins` 保留焊盘记录和坐标，并回查 SCH 页、引脚记录、坐标以及无标签单端支路、未定引脚和 No ERC 标记。`pcb_only_nets` 列出按源位号无 SCH 电气归网端点命中的 PCB 焊盘网络。

`summary` 汇总差异及比对范围。`COMPONENTKIND=2` 的 SCH 独有端点单列在 `mechanical_sch_only_terminals`。无有效器件归属的带网自由焊盘单列计入 `summary.unowned_netted_pads_count`，有器件归属但缺源位号的焊盘仍保留诊断。传入 `--review` 时，相关位号的 `comparison[].pcbNetDiff` 提供 JSON 追溯索引，Sheet3 继续使用原有列。

原生模式沿用单页几何归网，多页仅按明确且无冲突的同文网络标签或电源口聚合。匿名支路和层次端口保留原页，层次连接、总线、隐藏引脚及编译变体需使用同版正式网表复核。两种模式比较的 PCB 依据均为焊盘网络属性，物理铜连通和 DRC 需独立取证。

有同版编译网表时加 `--compiled pins.json`。该 JSON 含 `pcb_sha256`、`publication_evidence` 和 `nets`，每个网络含 `name` 及 `pins` 数组，端点含 `ref` 和 `pin`。按引脚集合与 PCB 焊盘网络属性对比，记录缺端点、多个候选、同组分裂和意外合并。PCB 物理铜连通及未提供的网络需用独立证据确认。

### 安规网络自动分域

```text
python scripts/read-altium.py --sch board.SchDoc --pcb board.PcbDoc --out design.json
python scripts/compare_pcb_connectivity.py design.json --partition-safety-domains --out domains.json
```

有同版编译网表时在第二条命令加 `--compiled pins.json`。输出 `safetyDomains.barrier_components`、`domains`、`unassigned_nets` 和连通分量的种子、网名及端点证据。初级、次级、桥接中点和未分域分别使用 `primary`、`secondary`、`bridge_midpoint`、`unassigned`。器件与网络组成二分图，分割时移除隔离边界候选，串联安规耦合电容和浮置继电器触点的中间网络单列。根据电路端点复核候选器件、无种子网络及种子冲突，再选出用于实际量测的网络与焊盘。

在合成示例中，SCH 的 `DEMO_RETURN` 和 PCB 的 `DEMO_RET_PCB` 都连接 `J1-2` 和 `C1-2`，可按相同的端点集合核对网名别名。确定该网络属于哪个安规域时，再核对它与隔离边界及已确认分域种子的连通关系。实际项目使用同版 SCH、PCB 或编译网表核对端点。

## PCB 图纸评审

用 [PCB 图纸评审入口](pcb-drawing-review.md) 整合分项证据。板框、叠构和开孔先核同版制造条件。布局项核对 MLCC 轴向、V-Cut 与热源。载流项分开记录走线成品铜厚、过孔孔壁铜厚、额定电流和允许温升。环路采用有依据的闭合路径，结合分域结果审查隔离窗口和敏感网。DFM 按铜边距、文字锚点和测试点筛查，最后以双面高清图、异常原图和同版制造层交叉复核。将对应记录与结论写入 `pcbReview`，安规路径引用 `pcbSafety` 的独立编号。

综合脚本的计划是 JSON 对象，以下分项工具使用对象数组。已有 `loop-area` 项可把 `track_records` 和 `evidence` 填到综合计划的 `loops[]`。几何量测沿用同一原生记录号，不依赖图像像素反推尺寸。

## PCB 工况与制造证据

用独立来源确认每条绝缘路径的工作电压、板材 CTI、污染等级和涂覆资质。填法、限值来源及适用范围见 [IEC 距离参考与公司 J/K](pcb-distance.md#iec-距离参考与公司-jk)。

```text
python scripts/pcb_process_evidence.py --pcb board.PcbDoc --plan process-plan.json --out process-evidence.json
```

`process-plan.json` 是对象数组。每项用 `id` 标识，`kind` 选择检查。记录每项 CAD 对象、铜厚、电流、制造图档或适用限值的取证位置。

| `kind` | 输入与结果 |
| --- | --- |
| `trace-section` | 提供外层的 `track_records`、`minimum_copper_um` 和 `evidence`。用所选直线段的最小名义宽度计算截面积。 |
| `loop-area` | 按路径顺序提供外层同层闭合直线的 `track_records` 和 `evidence`。输出投影面积。 |
| `ipc2152-ampacity` | 提供 `width_mm` 或同层 `track_records`、`minimum_copper_um`、`layer`（`external` 或 `internal`）及 `current_a` 或 `max_delta_t_c`。有原档线段时按较小宽度，层可由原档推得。`ambient_c` 默认 25 °C，目标温升默认 10 °C。电流达到估算载流的 90% 时预警，超过估算载流时判为超限。仅给目标温升时输出载流参考。 |
| `mlcc-edge-clearance` | 默认识别 `C` 位号及常见贴片封装，可用 `refs` 指定位号。量测焊盘及可读本体投影到板外轮廓的最短距离，缺省低于 2 mm 告警、低于 3 mm 关注。阈值可由 `warn_mm` 和 `attention_mm` 修改。有同版制造依据时，`v_cuts` 每项填 `id`、`xy_mm` 折线和 `evidence`，输出分别到板边和 V-Cut 的最近点。 |
| `inner-layer-clearance` | 读取铜层叠构。双层板返回 `layer_count_detected: 2` 和 `not_applicable_2_layer`。受支持的内信号层输出镀通孔或过孔投影至不同网络铜的最短间距，并单列已保存铜面孔洞的反焊盘距离。 |

走线选取使用 `Tracks6` 的零起始记录号。宽度和铜厚已明确、且无需读取任何 CAD 对象的载流计算可省略 `--pcb`。载流计算采用 IPC-2221 历史经验式，作为 IPC-2152 图表或实测之前的持续电流估算。实板温升受安装、铜面、叠构和并行导体影响。含负片内电层时，输出能明确定位的名义 `PlaneClearance` 规则或制造图档证据缺口。加工后反焊盘、未保存或未覆盖的铜面积需用同版制造图档或 AD 输出复核。[IPC-2152](https://www.ipc.org/TOC/IPC-2152.pdf) · [IPC 载流图表与实板差异](https://www.ipc.org/system/files/technical_resource/E7%26S22_03.pdf) · [Murata MLCC 布局与板弯应力](https://article.murata.com/en-us/article/layout-helps-prevent-chip-mlcc-from-cracking)
