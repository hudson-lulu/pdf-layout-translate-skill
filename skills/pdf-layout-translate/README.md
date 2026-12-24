# 文献 PDF 原位翻译

给 Claude Code：把本文件夹放进 `~/.claude/skills/`，然后说“把这篇 PDF 翻译成中文”。

给其他 AI（Codex、Cursor、Gemini CLI 等能运行命令的 AI）：把本文件夹交给它，然后说：

> 先完整阅读这个文件夹里的 SKILL.md，再按步骤把 xxx.pdf 翻译成中文。

只能聊天、不能运行 Python 的网页版 AI 无法独立完成。可以由你在电脑上运行 extract，把 `batches` 里的文件和 SKILL.md 的“第 2 步”交给它翻译，存好译文后再运行 check 和 render。

环境：Python 3.9 以上；首次运行需联网安装两个依赖。
