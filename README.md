# pdf-layout-translate：文献 PDF 原位翻译

把整篇论文译成中文（或其他语言），译文放回原文所在的位置。图片、线条、公式、作者名、页眉和参考文献保持原样。

最后得到两个 PDF：一份译文版，一份左原文、右译文的对照版。用普通 PDF 阅读器就能看、批注和打印。

*An AI skill that translates a paper PDF in place: the translation sits where the original text was, while figures, formulas and references stay untouched. It outputs a translated PDF and a side-by-side PDF. Instructions are in Chinese.*

## 怎么用

装好后，对 AI 说：

> 把这篇 PDF 翻译成中文

它会按四步做：

1. **拆段**：用脚本读出每段文字的位置、字体和上下标，并挑出本文用到的术语。
2. **翻译**：由你正在用的 AI 直接翻译，不需要另外申请翻译接口或密钥。
3. **校验**：检查漏译、被缩写的段落、缺失的数字、图表编号和常见错译，有错必须先改。
4. **回填**：把译文写回原位，生成两个 PDF，原文件不会被改动。

## 安装

**Claude Code**

```
/plugin marketplace add hudson-lulu/pdf-layout-translate-skill
/plugin install pdf-layout-translate@pdf-layout-translate-skill
```

**手动安装**：把 `skills/pdf-layout-translate` 文件夹复制到 `~/.claude/skills/`。

**其他 AI**（需要能读写文件、运行命令）：把 `skills/pdf-layout-translate` 文件夹交给它，然后说：

> 先完整阅读这个文件夹里的 SKILL.md，再按步骤把 xxx.pdf 翻译成中文。

需要 Python 3.9 以上。首次运行会联网安装 PyMuPDF 和 fontTools，装在 `~/.cache/pdf-layout-translate`，不影响电脑上其他 Python 环境。

## 内置规则

都在 [references](skills/pdf-layout-translate/references) 里，用记事本就能改：

| 文件 | 内容 |
|---|---|
| `terms-zh.json` | 318 条中文术语，以生物医学为主 |
| `traps-zh.json` | 54 条常见错译，命中就报错，例如把 digital ulcer 译成“数字溃疡” |
| `rules.json` | 缩写拦截门槛等数值 |

## 使用前请知道

- **译文仍要人工审校。** 脚本能查漏译和已知错词，查不出意思译反或修饰关系错误。译文质量也取决于你用的模型。
- **扫描件不能直接用**，要先用 OCR 加上文字层。图片里的文字不翻译。
- **不支持**译成阿拉伯语、希伯来语、泰语、印地语等语言。
- **内置术语和错译表只有中文。** 译成其他语言也能运行，但少了这两项检查。
- **测试范围：** 完整翻译过一篇 43 页的论文；另有 20 篇只用占位文字测过排版，其中一篇有 2 段放不下。目前只在 macOS 和 Claude 上实测过，Windows、Linux 和其他 AI 还没有测试。
- **版权：** 仓库里不含任何论文或译文。论文通常有版权，自己阅读之外，公开分享译文前请先查清许可。

## 许可

[MIT](LICENSE)。依赖的 PyMuPDF 采用 AGPL 或商业许可，由脚本在首次运行时从官方渠道下载，不包含在本仓库中；商用或再分发前请自行确认其许可要求。
