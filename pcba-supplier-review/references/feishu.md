# 飞书电子表格交付

工程师在审核请求中选择飞书电子表格时，按 [生成及回读 Excel](workbook.md) 在本机任务目录生成并核对审核工作簿。已有符合模板的审核工作簿可以直接使用。发布时通过飞书 Sheets API 写入报告单元格和版式。SCH、PCB、BOM、Checklist 源文件和工作副本留在已有的取证环境中。报告里的证据定位优先使用板号、图纸页、位号、工作表行号或提交包内相对路径。

## 接入和运行

用 `npm install -g @larksuite/cli` 安装飞书 CLI，Windows 也可安装官方发布的可执行文件。已有公司批准的应用配置时，直接用 `lark-cli api GET /open-apis/bot/v3/info --as bot` 核对。首次配置可用 `lark-cli config init --new`。应用发布版本需要 `sheets:spreadsheet:create`、`sheets:spreadsheet:write_only` 和 `sheets:spreadsheet:read`。应用需具备 `sheets:spreadsheet:readonly` 或相应的完整表格权限，以便按原类型回读单元格。脚本需要安装了 `openpyxl` 的 Python。可以用 `--cli` 指定 CLI 可执行文件。[飞书 CLI 安装指南](https://open.feishu.cn/document/no_class/mcp-archive/feishu-cli-installation-guide.md) · [读取单个范围](https://open.feishu.cn/document/ukTMukTMukTM/ugTMzUjL4EzM14COxMTN)

```powershell
python pcba-supplier-review/scripts/publish-feishu.py 'D:\PCBA\review-task\audit.xlsx' --dry-run
python pcba-supplier-review/scripts/publish-feishu.py 'D:\PCBA\review-task\audit.xlsx' --title '控制板 V1.2 供应商资料初筛' --state 'D:\PCBA\review-task\audit.feishu-state.json'
```

`--dry-run` 在本机核对工作表范围、各页签的 `images` 数量和可能存在的转换差异。正式发布可用 `--folder-token` 指定应用和复核人员均已获授权的文件夹。省略时报告建在应用的云空间。以应用身份创建文档、写入和回读，CLI 显式指定 `--as bot`。若应用权限不足，报告相关操作和权限缺口。通过个人账号执行某项操作须取得用户对该操作和身份的明确许可。

发布先写入表格值和样式，再通过 `sheets +cells-set-image --spreadsheet-token <token> --sheet-id <id> --range D12 --image <本地相对路径> --as bot` 将纯 `embed-image` 写入原位置单元格，如 Sheet4 的 `D12`。写图是该单元格的最后一次内容写入。Sheet4 定位标题已印在 PNG 顶部，随图片显示。状态文件按 `工作表名:embed-image:<单元格>` 记录进度。续跑旧版未完成发布时，按新步骤在原表重新写图。带图报告的应用还需要 `drive:file:upload`。合并、公式、数值或重复锚点的转换限制随预检警告列出。[飞书素材上传](https://open.feishu.cn/document/server-docs/docs/drive-v1/media/upload_all) · [飞书 CLI 单元格写入](https://github.com/larksuite/cli/blob/main/skills/lark-sheets/references/lark-sheets-write-cells.md)

飞书发布沿用本地工作簿的页签顺序。完整审核的基础页签依次为「原理图评审」「原理图Checklist」「原理图与BOM」「PCB爬电距离检查」，随后是按需追加的「整机协同排查」和「待补充资料清单」。已启用的「工程师整改总览」排在首页。独立 PCB 距离审核含 PCB 详情及可选总览。

「原理图评审」冻结前 6 行和前 2 列，对应 Excel 的 `C7`。第 6 行为逐器件选型表头，明细从第 7 行开始。明细之后留一行，再完整显示功能模块汇总。第 5 行的「↓ 模块汇总」与汇总标题行的「↑ 返回顶部」按 `HYPERLINK` 公式传入。本地 `feishu_workbook.read_workbook()` 可核对冻结行列数，`--dry-run` 输出各页签的转换警告。发布后在飞书页面点验两个页内跳转，以及启用总览时的器件明细与返回总览跳转。

发布前按本地工作簿的 `missingMaterials[]` 口径核对「待补充资料清单」。清单收纳需供应商或协同方提供的定制、非标或项目专属器件规格书、版本发布基线、PCB 制板资料与同版编译网表、单板实测证据，以及整机负载、安规、工艺、固件和结构资料。通用市售标准件规格书由审图方自行查证，禁止向工程师或供应商索要或列入清单。公开检索无果的标准件例外只登记所缺的具体放行品牌料号或非公开原厂版次页，核对「补充目的与验收要点」中有相应检索记录和缺口说明。[工作簿数据规范](workbook.md#待补充资料清单)

## 回读和交付

1. 核对工作表名称及顺序、单元格的值和公式、冻结、合并、筛选、条件格式和 Checklist 下拉。标准审核工作簿保留模板的主要格式及数字类型。确认判定和备注分列、工程师列留空、安规底线以下为 NG，以及满足底线但低于公司推荐值的项目为黄色 OK。有「整机协同排查」时一并核对状态汇总、关联位号、类别及协同角色筛选和空白确认列。有「待补充资料清单」时核对 `DOC-xx`、关联范围、按提供方筛选、状态计数、冻结和空白收件核对列。启用总览时同时核对「待提供」数量。查看回执中的转换差异。
2. 回读含图单元格时，核对 `rich_text` 中存在 `type` 为 `embed-image` 且 `image_token` 非空的条目。其余单元格继续核对原值和公式。交付 `status=verified` 回执中的飞书链接，列出实际页签和回执报告的格式差异。抽查 Sheet4 图片位置、图顶定位标题的可读性及 K 列的端点和原生记录号。
3. 发布状态默认保存在工作簿旁的 `<文件名>.feishu-state.json`。中途失败时，用同一份工作簿、标题、文件夹和状态路径重跑，继续已记录的表格。若创建无回执，先在应用云空间核对是否已生成同名表格。已创建的工作表名称、顺序或合并范围发生意外变更时，先核对已有表格和状态。
4. 分享权限和机器人消息仅在用户明确请求对应操作时办理。分别确认表格、目标协作者和权限等级。给团队复核时，核对目标人员能否打开或编辑链接，按请求记录授权及发送结果。
