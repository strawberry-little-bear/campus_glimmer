# -*- coding: utf-8 -*-
"""模板继承结构契约：base 的插槽必须是兄弟节点，脚本不能混进页面主体。

Django 允许 block 嵌套，但本站的 `content` 是页面主体，`extra_css` 和
`extra_js` 是 base 预留的头部/页尾插槽。如果把插槽嵌进 `content`，样式和脚本
仍可能执行，却会被渲染进 `<main>` 或 `<head>` 的错误层级，行为只差一个运行
环境或一次 DOM 修改就能变成真实回归。之前失物表单的 `extra_js` 就曾嵌进
`content`，所以这里用 Django 自己的解析器钉住三件事：

1. 所有模板先能解析（block 不平衡直接在这里失败）。
2. 继承 base 的页面插槽都是顶层 block。
3. `content` 里不再出现内联 `<script>`；页尾脚本统一走 `extra_js`。
"""

from pathlib import Path

from django.template import engines
from django.template.base import TextNode
from django.template.loader_tags import BlockNode
from django.test import SimpleTestCase

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / 'templates'


class TemplateStructureContractTests(SimpleTestCase):
    @staticmethod
    def _template(relative_path):
        return engines['django'].engine.get_template(relative_path.as_posix())

    @staticmethod
    def _blocks(nodelist, ancestry=()):
        for node in nodelist:
            if isinstance(node, BlockNode):
                yield node, ancestry + (node.name,)
                yield from TemplateStructureContractTests._blocks(
                    node.nodelist, ancestry + (node.name,),
                )
            elif hasattr(node, 'nodelist'):
                yield from TemplateStructureContractTests._blocks(
                    node.nodelist, ancestry,
                )

    def _all_templates(self):
        for path in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = path.relative_to(TEMPLATES_DIR)
            yield relative, self._template(relative)

    def test_every_template_uses_balanced_blocks(self):
        problems = []
        for relative, _template in self._all_templates():
            try:
                engines['django'].engine.get_template(relative.as_posix())
            except Exception as error:
                problems.append(f'{relative.as_posix()}: {error}')
        self.assertEqual(problems, [], '\n'.join(problems))

    def test_page_slots_stay_top_level_in_child_templates(self):
        problems = []
        for relative, template in self._all_templates():
            if relative.as_posix() == 'base.html':
                continue
            for block, ancestry in self._blocks(template.nodelist):
                if len(ancestry) > 1:
                    problems.append(
                        f'{relative.as_posix()}: {block.name} 嵌在 {" > ".join(ancestry)}'
                    )
        self.assertEqual(
            problems, [],
            '子模板的 block 必须互相平级。base 只暴露 title/content/extra_css/'
            'extra_js 这类页面插槽；把一个 block 放进另一个 block 会改变它的'
            '渲染层级，之前 extra_js 曾被渲染进 main。\n' + '\n'.join(problems),
        )

    def test_content_blocks_do_not_render_inline_scripts(self):
        problems = []
        for relative, template in self._all_templates():
            for block, ancestry in self._blocks(template.nodelist):
                if block.name != 'content':
                    continue
                has_script = any(
                    '<script' in text.s.lower()
                    for text in block.nodelist.get_nodes_by_type(TextNode)
                )
                if has_script:
                    problems.append(relative.as_posix())
        self.assertEqual(
            problems, [],
            'content block 不能直接渲染 <script>。页面脚本应放在 extra_js，'
            '这样会进入 body 尾部、Bootstrap 和主脚本之后，也不会污染 main '
            '的可读内容。\n' + '\n'.join(problems),
        )

    def test_base_exposes_the_expected_page_slots(self):
        template = self._template(Path('base.html'))
        names = [block.name for block, _ancestry in self._blocks(template.nodelist)]
        self.assertEqual(names, ['title', 'extra_css', 'content', 'extra_js'])
