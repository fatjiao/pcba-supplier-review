# 飞书电子表格交付

工程师在审核请求中选择飞书电子表格时，按 [生成及回读 Excel](workbook.md) 在本机任务目录生成并核对审核工作簿。已有符合模板的审核工作簿可以直接使用。发布时通过飞书 Sheets API 写入报告单元格和版式。SCH、PCB、BOM、Checklist 源文件和工作副本留在已有的取证环境中。报告里的证据定位优先使用板号、图纸页、位号、工作表行号或提交包内相对路径。

## 接入和运行

用 `npm install -g @larksuite/cli` 安装飞书 CLI，Windows 也可安装官方发布的可执行文件。已有公司批准的应用配置时，直接用 `lark-cli api GET /open-apis/bot/v3/info --as bot` 核对。首次配置可用 `lark-cli config init --new`。应用发布版本需要 `sheets:spreadsheet:create`、`sheets:spreadsheet:write_only` 和 `sheets:spreadsheet:read`。应用需具备 `sheets:spreadsheet:readonly` 或相应的完整表格权限，以便按原类型回读单元格。脚本需要安装了 `openpyxl` 的 Python。可以用 `--cli` 指定 CLI 可执行文件。[飞书 CLI 安装指南](https://open.feishu.cn/document/no_class/mcp-archive/feishu-cli-installation-guide.md) · [读取单个范围](https://open.feishu.cn/document/ukTMukTMukTM/ugTMzUjL4EzM14COxMTN)

```powershell
python pcba-supplier-review/scripts/publish-feishu.py 'D:\PCBA\review-task\audit.xlsx' --dry-run
python pcba-supplier-review/scripts/publish-feishu.py 'D:\PCBA\review-task\audit.xlsx' --title '控制板 V1.2 供应商资料初筛' --state 'D:\PCBA\review-task\audit.feishu-state.json'
```

`--dry-run` 仅在本机解析工作簿，不连接飞书，也不生成发布状态文件。正式发布可用 `--folder-token` 指定应用和复核人员均已获授权的文件夹。省略时报告建在应用的云空间。以应用身份创建文档、写入和回读，CLI 显式指定 `--as bot`。若应用权限不足，报告相关操作和权限缺口。通过个人账号执行某项操作须取得用户对该操作和身份的明确许可。

## 页签与图片预检

飞书沿用 Excel 页签顺序。基础页签依次为「原理图评审」「原理图Checklist」「原理图与BOM」「PCB爬电距离检查」，随后按需追加「PCB图纸评审」「整机协同排查」「待补充资料清单」。启用 `--dashboard` 时「工程师整改总览」排在首页，全量共 8 表。省略 `pcbReview` 或传入 `null`、`[]` 时沿用原有表序。独立生成时，`build-review.py --pcb-review-only` 仅输出「PCB图纸评审」，`--pcb-only` 仅输出「PCB爬电距离检查」，两种模式均可附加总览。

带图工作簿需要 Pillow。核对预检回执中的页签名、范围、`images` 和 `warnings`。含图的「PCB图纸评审」另列出可发布的 `inline_images` 与 `appendix_images`。正常生成的报告应无警告，二者之和应等于该表图片总数。

| 页签 | Excel 图片锚点 | 核对内容 |
| --- | --- | --- |
| PCB爬电距离检查 | D 列明细 | 局部图标题与 K 列量测端点、记录号一致 |
| PCB图纸评审 | F6 起的明细单元格 | 每行至多一图，图顶定位与 A 列编号、E 列目标、J 列证据对应 |
| PCB图纸评审 | 筛选范围下方，每幅附图标题下一行的 A 列空单元格 | 正反面整板图及其他附图逐张提取，保留 PNG 原始像素与文件内容 |

`feishu_workbook.read_workbook()` 的 `embedded_images` 可按 `cell` 逐项核对锚点，用 `pixel_width`、`pixel_height` 核对原图尺寸。合并区、公式、非文本值、重复锚点，以及图纸明细图片错列等问题会产生警告。检查 `publish` 为假的图片，修复源工作簿后重新预检。按[PCB 图纸评审](pcb-drawing-review.md)在本地打开原分辨率整板图与局部图交叉复核，避免依赖单元格缩略图判断极性或细间距。

## 纯图片写入

脚本先完成所有页签的值、公式和样式写入，再逐个锚点调用 `lark-cli sheets +cells-set-image --spreadsheet-token <token> --sheet-id <id> --range F6 --image <本地相对路径> --as bot`。每个目标单元格最终只保存 `embed-image`，不再回写定位文字。发布前确认局部 PNG 顶部已印一行定位标题。状态文件按 `工作表名:embed-image:<单元格>` 记录进度。续跑旧版未完成发布时，按新步骤在原表重新写图。带图报告的应用还需要 `drive:file:upload`。[飞书素材上传](https://open.feishu.cn/document/server-docs/docs/drive-v1/media/upload_all) · [飞书 CLI 单元格写入](https://github.com/larksuite/cli/blob/main/skills/lark-sheets/references/lark-sheets-write-cells.md)

## 其他页签核对

「原理图评审」冻结前 6 行和前 2 列，对应 Excel 的 `C7`。第 6 行为逐器件选型表头，明细从第 7 行开始。明细之后留一行，再完整显示功能模块汇总。第 5 行的「↓ 模块汇总」与汇总标题行的「↑ 返回顶部」按 `HYPERLINK` 公式传入。本地 `feishu_workbook.read_workbook()` 可核对冻结行列数，`--dry-run` 输出各页签的转换警告。发布后在飞书页面点验两个页内跳转，以及启用总览时的器件明细与返回总览跳转。

发布前按本地工作簿的 `missingMaterials[]` 口径核对「待补充资料清单」。清单收纳需供应商或协同方提供的定制、非标或项目专属器件规格书、版本发布基线、PCB 制板资料与同版编译网表、单板实测证据，以及整机负载、安规、工艺、固件和结构资料。通用市售标准件规格书由审图方自行查证，禁止向工程师或供应商索要或列入清单。公开检索无果的标准件例外只登记所缺的具体放行品牌料号或非公开原厂版次页，核对「补充目的与验收要点」中有相应检索记录和缺口说明。[工作簿数据规范](workbook.md#待补充资料清单)

## 回读和交付

1. 核对工作表名称及顺序、单元格的值和公式、冻结、合并、筛选、条件格式和 Checklist 下拉。标准审核工作簿保留模板的主要格式及数字类型。确认判定和备注分列、工程师列留空、安规底线以下为 NG，以及满足底线但低于公司推荐值的项目为黄色 OK。有「整机协同排查」时一并核对状态汇总、关联位号、类别及协同角色筛选和空白确认列。有「待补充资料清单」时核对 `DOC-xx`、关联范围、按提供方筛选、状态计数、冻结和空白收件核对列。启用总览时同时核对「待提供」数量。查看回执中的转换差异。
2. 「PCB图纸评审」应冻结前 5 行、前 2 列（`C6`），第 5 行开启筛选，K 列浅黄留空。复核第 4 行总数、NG、关注与待确认合计、OK 和 NC。总览统计 NG、关注、待确认三类，点验问题跳转及返回总览链接。
3. 脚本用 `+cells-get` 逐格回读行图与表尾图，核对行列坐标、响应完整性及 `rich_text` 中的 `embed-image` 条目。其 `image_token` 须为去除空白后非空的字符串。其余单元格继续核对原值和公式。另在飞书页面点开图片，抽查图顶标题、目标位置与原生记录号，确认整板图可读。
4. 发布状态默认保存在工作簿旁的 `<文件名>.feishu-state.json`。回读目标单元格确认缺少有效图片 token 时，发布失败并撤销该格的写图完成记录。使用同一份工作簿、标题、文件夹和状态路径重跑，脚本将补写该格并重新核验。若创建无回执，先在应用云空间核对是否已生成同名表格。已创建的工作表名称、顺序或合并范围发生意外变更时，先核对已有表格和状态。
5. 交付 `status=verified` 回执中的飞书链接，列出实际页签和回执报告的格式差异。分享权限和机器人消息仅在用户明确请求对应操作时办理。分别确认表格、目标协作者和权限等级。给团队复核时，核对目标人员能否打开或编辑链接，按请求记录授权及发送结果。
