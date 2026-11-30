"""页面语义守卫：标题层级、表单标签、可访问名称、表格名称、分页名称、图片替代文本。

这一层以前靠浏览器审计兜。浏览器审计有两个绕不开的代价：一是要起真实服务、
装驱动、逐页访问，跑一轮以小时计；二是它只看得到当前数据恰好渲染出来的分支，
没数据的空状态、别人的视角、只有发布者看得见的区块，全都测不到。

于是真实缺陷会以很低的概率漏过去：商品详情页用 h6 写「商品描述」，在首页到
h1 之后直接跳了五级；卡片标题用 h3，让整个列表页从 h1 跳到 h3；八处空状态
提示用 h3，读屏软件里跟同级正文标题混在一起。这些问题在页面上看不出来，
在 DOM 里一目了然。

这里用 Django test client 渲染同一批页面，再配一个 stdlib 的轻量 DOM 做同样的
检查。没有新依赖，跑起来是秒级，可以挂在每次提交上。

以下检查各有分工：

1. TemplateHeadingOrderTests 只读模板文件，不渲染。它能在没有数据、没有请求的
   情况下发现标题跳级，覆盖浏览器审计够不到的分支（空状态、他人视角）。
2. RenderedPageSemanticsTests 用一套演示数据把主要页面都渲染一遍，检查表单
   控件有没有标签、可交互元素有没有可访问名称、图片有没有 alt，以及 id 引用
   是否完整。前两项只有在真实 DOM 里才查得出来，静态扫描给不出答案。
3. TouchTargetTests 盯导航链接的触控尺寸。鼠标点得中的东西手指不一定点得中，
   而导航是唯一出现在每一页上的交互元素。
4. TableAccessibleNameTests 扫模板源，要求每张 <table> 都有可访问名称。三百多
   张表里运营看板占了大半，且大量挂在 {% if has_data %} 分支上，渲染态检查只能
   点亮演示数据恰好命中的一百多张，只有静态扫才覆盖得到空状态和他人视角。
5. PaginationAccessibleNameTests 扫模板源，要求每个分页链接都读得出名字、
   当前页带 aria-current="page"。分页按钮长得都一样——一个图标或一串数字，
   同页出现多个分页器时更是完全无法分辨；而它只在数据够多页时才渲染出来，
   演示数据不特意造够页数就照不到，只能静态扫。
6. DecorativeIconSemanticsTests 扫模板源，要求 Bootstrap 图标显式标记 aria-hidden。图标字体本身不该被当作文字朗读，名称必须放在相邻文本或父级控件上。

7. GridFirstCellTests 约束窄首列网格的首格内容。第一轨写成
   42px / 72px / 89.6px 这类固定长度时，首格自然是图标、时间戳、序号这类一两个字的东西；
   模板长大后有人往同一行塞九字标签，轨道放不下就折行，行高从 20px 涨到 59px。
   浏览器审计要逐页逐宽度量才抓得到，这里改成扫样式表 + 模板源。

8. SearchComboboxSemanticsTests 锁定全局搜索建议的组合框状态。输入框、
   aria-controls、aria-expanded、listbox 名称和 JS 维护的 option/active-descendant
   状态必须同时存在，否则自动补全对辅助技术就退化成一个普通输入框。
9. MailboxTabSemanticsTests 锁定收件箱标签页的 tab/tablist/tabpanel 关系。
   选中态、可聚焦位置和面板归属都要能在模板源里直接读到。
10. DeferredSectionRetrySemanticsTests 锁定懒加载分区失败态的重试语义。
    键盘用户必须能聚焦并用 Enter/Space 触发，不能只剩一个 click-only 提示。

第 2 类里的 id 引用完整性是后来补的，起因是一次真实的线上缺陷：Django 的
BoundField.aria_describedby 会自动拼出 `id_<字段名>_helptext` /
`id_<字段名>_error`，而模板把 help_text 和错误渲染成了不带 id 的元素，于是
全站几十个表单的帮助文字和错误提示对读屏软件完全不可见——页面上看不出来，
DOM 里一抓一个准。重复 id 更隐蔽：HTMLParser 用「不存在才记」的方式收集
by_id，第二次出现会被静默折叠，上面几类检查对它完全免疫。
"""

import re
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from chat_messages.models import PrivateMessage
from listings.views import BULK_LISTING_IMAGE_QUEUE_SESSION_KEY
from listings.models import (
    CampusCampaign,
    CampusLocation,
    Category,
    DemandPost,
    DemandResponse,
    GiftApplication,
    Item,
    LostFoundLead,
    LostFoundPost,
    LostFoundReport,
    MeetingAppointment,
    MeetingIncident,
    Order,
    OrderDispute,
    Report,
    SavedSearch,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = PROJECT_ROOT / 'templates'
STYLESHEET = PROJECT_ROOT / 'static' / 'css' / 'style.css'

# 自闭合标签，HTMLParser 不会为它们调用 handle_endtag。
VOID_TAGS = frozenset({
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
    'link', 'meta', 'param', 'source', 'track', 'wbr',
})
# 内容不进入可访问名称计算的容器。
OPAQUE_TAGS = frozenset({'script', 'style', 'template', 'noscript', 'svg'})
HEADING_TAGS = frozenset({'h1', 'h2', 'h3', 'h4', 'h5', 'h6'})
CONTROL_TAGS = frozenset({'input', 'select', 'textarea'})
INTERACTIVE_TAGS = frozenset({'a', 'button', 'summary'})
# 这些 input 不承担需要朗读出来的输入语义，跳过标签检查。
LABEL_EXEMPT_TYPES = frozenset({'hidden', 'submit', 'button', 'reset', 'image'})


class _Node:
    __slots__ = ('tag', 'attrs', 'children', 'parent')

    def __init__(self, tag, attrs, parent):
        self.tag = tag
        self.attrs = attrs
        self.children = []
        self.parent = parent


class _TreeBuilder(HTMLParser):
    """把 HTML 摊成一棵够用的树。

    Django 模板渲染出来的 HTML 是良构的，但页面里嵌的内联脚本不是。
    handle_endtag 因此按「从栈顶往回找第一个同名标签」处理，遇到脚本里的
    字面 </div> 也不会把整棵树掀翻。
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node('#root', {}, None)
        self.stack = [self.root]
        self.by_id = {}
        self.labelled_ids = set()
        # 每一次出现都记下来，不折叠。by_id 故意只留第一个，重复 id 会被它
        # 悄悄吃掉，而重复 id 是真实缺陷：label for / aria-labelledby /
        # document.getElementById 全都只命中第一个。
        self.id_occurrences = []

    def _record_id(self, node):
        node_id = node.attrs.get('id')
        if node_id:
            self.id_occurrences.append((node_id, node.tag))
            if node_id not in self.by_id:
                self.by_id[node_id] = node

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, dict(attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        if tag == 'label' and node.attrs.get('for'):
            self.labelled_ids.add(node.attrs['for'])
        self._record_id(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag, dict(attrs), self.stack[-1])
        self.stack[-1].children.append(node)
        self._record_id(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)
def _parse(html):
    builder = _TreeBuilder()
    builder.feed(html)
    return builder


def _text_of(node):
    parts = []

    def walk(current):
        for child in current.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag not in OPAQUE_TAGS:
                walk(child)

    walk(node)
    return re.sub(r'\s+', ' ', ''.join(parts)).strip()


def _iter_nodes(node, tags=None):
    for child in node.children:
        if isinstance(child, str) or child.tag in OPAQUE_TAGS:
            continue
        if tags is None or child.tag in tags:
            yield child
        yield from _iter_nodes(child, tags)


def _nav_current_labels(html):
    """Return the labels marked as the current page inside the global nav."""
    builder = _parse(html)
    nav = next(
        (node for node in _iter_nodes(builder.root, {'nav'})
         if 'site-nav' in (node.attrs.get('class') or '').split()),
        None,
    )
    if nav is None:
        return []
    return [
        _text_of(link)
        for link in _iter_nodes(nav, {'a'})
        if link.attrs.get('aria-current') == 'page'
    ]


def _is_hidden(node):
    attrs = node.attrs
    if 'hidden' in attrs:
        return True
    if (attrs.get('aria-hidden') or '').lower() == 'true':
        return True
    if (attrs.get('type') or '').lower() == 'hidden':
        return True
    parent = node.parent
    while parent is not None and parent.tag != '#root':
        if parent.tag in OPAQUE_TAGS or _is_hidden(parent):
            return True
        parent = parent.parent
    return False


def _has_label(node, labelled_ids):
    if node.attrs.get('aria-label', '').strip():
        return True
    if node.attrs.get('aria-labelledby', '').strip():
        return True
    if node.attrs.get('id') and node.attrs['id'] in labelled_ids:
        return True
    parent = node.parent
    while parent is not None and parent.tag != '#root':
        if parent.tag == 'label':
            return True
        parent = parent.parent
    return False


def _accessible_name(node, by_id):
    label = node.attrs.get('aria-label', '').strip()
    if label:
        return label
    labelled_by = node.attrs.get('aria-labelledby', '').strip()
    if labelled_by:
        parts = [_text_of(by_id[i]) for i in labelled_by.split() if i in by_id]
        joined = ' '.join(part for part in parts if part).strip()
        if joined:
            return joined
    text = _text_of(node)
    if text:
        return text
    title = node.attrs.get('title', '').strip()
    if title:
        return title
    for image in _iter_nodes(node, {'img'}):
        alt = image.attrs.get('alt', '').strip()
        if alt:
            return alt
    return node.attrs.get('value', '').strip()


# 这些属性的值是一个或多个 id，指向文档里必须真实存在的元素。
IDREF_ATTRS = (
    'for', 'aria-labelledby', 'aria-describedby', 'aria-controls',
    'aria-owns', 'aria-details', 'aria-errormessage', 'aria-flowto',
)


def _id_reference_problems(html):
    """返回 (重复 id, 悬空或空的 id 引用) 两组问题。

    两类都是「页面不报错、只有辅助技术受害」的缺陷：

    - 重复 id：第二个同名元素对 label for / aria-labelledby / JS 查询都不存在，
      用户点标签聚焦到的是另一个控件。
    - 悬空引用：for / aria-* 指向一个不存在的 id。Django 的
      BoundField.aria_describedby 会自动拼 `id_<字段名>_helptext` 和
      `id_<字段名>_error`，模板只要把帮助文字、错误提示渲染成不带 id 的元素，
      引用就全悬空——帮助文字和错误提示对读屏软件直接消失。
    - 空引用：for="" 这种。Django 的 RadioSelect.id_for_label 刻意返回空串，
      模板无条件写 for="{{ field.id_for_label }}" 就会得到 for=""。
    """
    builder = _parse(html)

    occurrences = {}
    for node_id, tag in builder.id_occurrences:
        occurrences.setdefault(node_id, []).append(tag)
    duplicates = [
        'id %s 出现 %d 次（%s）' % (node_id, len(tags), ','.join(tags))
        for node_id, tags in sorted(occurrences.items()) if len(tags) > 1
    ]

    dangling = []
    for node in _iter_nodes(builder.root):
        for attr in IDREF_ATTRS:
            if attr not in node.attrs:
                continue
            raw = node.attrs.get(attr, '') or ''
            if not raw.strip():
                dangling.append('<%s %s=""> 是空引用' % (node.tag, attr))
                continue
            for ref in raw.split():
                if ref and ref not in builder.by_id:
                    dangling.append('<%s %s=%r> 指向不存在的 id %s' % (
                        node.tag, attr, raw, ref))
    return duplicates, dangling


def _heading_problems(html):
    """按文档顺序走一遍标题，返回所有跳级的可读描述。"""
    builder = _parse(html)
    seen = []
    for heading in _iter_nodes(builder.root, HEADING_TAGS):
        if _is_hidden(heading):
            continue
        seen.append((int(heading.tag[1]), _text_of(heading)[:40]))

    problems = []
    for index, (level, text) in enumerate(seen):
        if index == 0:
            if level != 1:
                problems.append('第一个标题是 h%d（%s）' % (level, text))
        elif level > seen[index - 1][0] + 1:
            problems.append('h%d 跳到 h%d（%s）' % (seen[index - 1][0], level, text))
    return problems


def _semantics_problems(html):
    """返回 (表单缺标签, 无可访问名称, 图片缺 alt) 三组问题。"""
    builder = _parse(html)
    unlabelled = []
    for control in _iter_nodes(builder.root, CONTROL_TAGS):
        if _is_hidden(control):
            continue
        if (control.attrs.get('type') or '').lower() in LABEL_EXEMPT_TYPES:
            continue
        if not _has_label(control, builder.labelled_ids):
            unlabelled.append('<%s name=%s id=%s>' % (
                control.tag,
                control.attrs.get('name'),
                control.attrs.get('id'),
            ))

    nameless = []
    for element in _iter_nodes(builder.root, INTERACTIVE_TAGS):
        if _is_hidden(element):
            continue
        if element.tag == 'a' and 'href' not in element.attrs:
            continue
        if not _accessible_name(element, builder.by_id):
            nameless.append('<%s class=%s href=%s>' % (
                element.tag,
                element.attrs.get('class', ''),
                element.attrs.get('href', '')[:40],
            ))

    altless = []
    for image in _iter_nodes(builder.root, {'img'}):
        if _is_hidden(image) or 'alt' in image.attrs:
            continue
        altless.append('<img src=%s>' % image.attrs.get('src', '')[-40:])
    return unlabelled, nameless, altless
class TemplateHeadingOrderTests(SimpleTestCase):
    """模板里的标题必须逐级递进，不允许跳级。

    静态扫描而不渲染，是为了覆盖浏览器审计够不到的分支：空状态、只有发布者
    看得见的区块、需要特定权限才出现的区域。这些分支平时没有数据，浏览器里
    根本不会出现，一旦上线配上数据就成了残废页面。

    文件名以 `_` 开头的是分区片段，由父页面在 h1 之后 include，自身从 h2 起
    是正确结构，因此不参与检查。
    """

    HEADING = re.compile(r'<h([1-6])\b')
    HTML_COMMENT = re.compile(r'<!--.*?-->', re.S)
    # 同时吃开标签和闭标签，用来验证两者配得上。
    HEADING_TOKEN = re.compile(r'<h([1-6])\b[^>]*>|</h([1-6])>', re.I)

    def _levels(self, template):
        text = self.HTML_COMMENT.sub(' ', template.read_text(encoding='utf-8'))
        return [int(match.group(1)) for match in self.HEADING.finditer(text)]

    def test_page_templates_do_not_skip_heading_levels(self):
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            if template.name.startswith('_'):
                continue
            levels = self._levels(template)
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            for index, level in enumerate(levels):
                if index == 0:
                    if level != 1:
                        offenders.append('%s：第一个标题是 h%d' % (relative, level))
                elif level > levels[index - 1] + 1:
                    offenders.append('%s：h%d 跳到 h%d' % (
                        relative, levels[index - 1], level))

        self.assertEqual(
            offenders, [],
            '以下模板的标题层级有跳级，读屏软件里会丢失结构：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

    def test_heading_tags_are_properly_paired(self):
        """标题的开标签和闭标签必须配得上。

        真实踩过：把 `<h6 class="section-label">商品描述</h6>` 改成 h2 时只换了
        开标签，闭标签留在 h6。上面的层级扫描只数开标签，渲染态检查又依赖浏览器
        容错——两条守卫都看不见，页面照样正常显示，只有看源码才发现。
        标签不配对还会让阅读顺序依赖浏览器的猜测，不能指望它一直猜对。
        """
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = self.HTML_COMMENT.sub(' ', template.read_text(encoding='utf-8'))
            stack = []
            for match in self.HEADING_TOKEN.finditer(text):
                if match.group(1):
                    stack.append(int(match.group(1)))
                    continue
                closing = int(match.group(2))
                if not stack:
                    offenders.append('%s：多余的 </h%d>' % (relative, closing))
                elif stack[-1] != closing:
                    offenders.append('%s：<h%d> 被 </h%d> 闭合' % (
                        relative, stack[-1], closing))
                    stack.pop()
                else:
                    stack.pop()
            for level in stack:
                offenders.append('%s：<h%d> 没有闭合' % (relative, level))

        self.assertEqual(
            offenders, [],
            '以下模板的标题标签没有正确配对：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

    def test_partial_templates_start_below_the_page_heading(self):
        # 反向约束：片段从 h2 起是对的，但如果哪天片段里冒出 h1，
        # 页面上就会出现两个 h1。这条守着那个方向。
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('_*.html')):
            levels = self._levels(template)
            if levels and levels[0] < 2:
                offenders.append('%s：片段从 h%d 开始' % (
                    template.relative_to(TEMPLATES_DIR).as_posix(), levels[0]))

        self.assertEqual(offenders, [], '\n'.join('  ' + item for item in offenders))

class ImplicitSubmitTests(SimpleTestCase):
    """select 控件不能把 onchange 自动提交当成唯一提交方式。

    键盘用户在部分浏览器里移动 option 就会触发 change，读屏用户却很难知道表单已经
    被提交。排序、统计周期和任务状态这类筛选都应保留显式“应用”按钮；这里从模板源
    扫一遍，防止旧模式回潮。
    """

    IMPLICIT_SUBMIT = re.compile(
        r"""onchange\s*=\s*["']this\.form\.submit\(\)["']""", re.I,
    )

    def test_filter_controls_have_explicit_submission(self):
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = template.read_text(encoding='utf-8')
            for match in self.IMPLICIT_SUBMIT.finditer(text):
                line = text.count('\n', 0, match.start()) + 1
                offenders.append('%s:%d' % (relative, line))

        self.assertEqual(
            offenders, [],
            '以下模板仍依赖 onchange 自动提交，键盘和读屏用户缺少明确动作：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

class InlineEventHandlerTests(SimpleTestCase):
    """模板不允许再写 on* 内联事件处理器。

    内联处理器要求 CSP 放行 unsafe-inline，也让行为散在各模板里无法统一。
    需要脚本参与的行为统一收敛到 main.js：提交确认用声明式的 data-confirm，
    其余交互用事件委托。这里扫模板源，防止旧模式回潮。
    """

    INLINE_HANDLER = re.compile(
        r"""\son(?:click|submit|change|input|load)\s*=""", re.I,
    )

    def test_templates_do_not_bind_inline_event_handlers(self):
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = template.read_text(encoding='utf-8')
            for match in self.INLINE_HANDLER.finditer(text):
                line = text.count('\n', 0, match.start()) + 1
                offenders.append('%s:%d' % (relative, line))

        self.assertEqual(
            offenders, [],
            '以下模板仍使用内联 on* 事件处理器，请改为 main.js 里的委托或 '
            'data-confirm 声明：\n' + '\n'.join('  ' + item for item in offenders),
        )


class ButtonTypeTests(SimpleTestCase):
    """每个 <button> 都要写显式 type。

    button 的默认 type 是 submit，浏览器行为没问题，但依赖默认值意味着
    任何人后续在表单里加一个“看起来像按钮”的控件都可能顺手触发提交。
    显式写出 type 让意图可见：submit 就是提交，button 就只是普通按钮。
    这里扫模板源，防止新的无 type 按钮混进来。
    """

    BUTTON_TAG = re.compile(r'<button\b([^>]*)>', re.I)
    TYPE_ATTR = re.compile(r'\btype\s*=', re.I)

    def test_every_button_has_an_explicit_type(self):
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = template.read_text(encoding='utf-8')
            for match in self.BUTTON_TAG.finditer(text):
                if self.TYPE_ATTR.search(match.group(1)):
                    continue
                line = text.count('\n', 0, match.start()) + 1
                offenders.append('%s:%d' % (relative, line))

        self.assertEqual(
            offenders, [],
            '以下模板里的 <button> 缺少显式 type，请写明 type="submit" 或 '
            'type="button"：\n' + '\n'.join('  ' + item for item in offenders),
        )


class DropdownToggleSemanticsTests(SimpleTestCase):
    """导航里的下拉触发器必须是真实按钮。

    原来“发布 / 管理 / 账户”三个下拉用 href="#" 的链接伪装按钮。它们不是
    链接目标，读屏软件会先读出一个无意义链接，键盘激活也可能把焦点带到
    页面顶部。改成 type="button" 后，行为语义和视觉样式保持一致，也让
    浏览器默认的下拉交互不再依赖空锚点。
    """

    def test_dropdown_toggles_expose_expandable_menu_state(self):
        """每个触发器都要说明自己展开的是什么，而且目标必须存在。

        Bootstrap 会在交互时更新 aria-expanded，但模板源本身也要有初始状态。
        没有初始状态时，读屏软件在第一次听到控件时不知道它是展开还是折叠；
        没有 aria-controls 时，辅助技术无法把触发器和随后的菜单关联起来。
        """
        offenders = []
        total = 0
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            builder = _parse(template.read_text(encoding='utf-8'))
            for node in _iter_nodes(builder.root):
                if node.attrs.get('data-bs-toggle') != 'dropdown':
                    continue
                total += 1
                problems = []
                if (node.attrs.get('aria-expanded') or '').strip() not in {'true', 'false'}:
                    problems.append('缺少初始 aria-expanded')
                controls = (node.attrs.get('aria-controls') or '').strip()
                if not controls:
                    problems.append('缺少 aria-controls')
                else:
                    menu = builder.by_id.get(controls)
                    classes = (menu.attrs.get('class') or '').split() if menu else []
                    if menu is None or 'dropdown-menu' not in classes:
                        problems.append(f'aria-controls 目标 #{controls} 不是 dropdown-menu')

                if problems:
                    offenders.append('%s: %s' % (
                        relative, '；'.join(problems)))

        self.assertGreater(total, 0, '没有扫到下拉触发器，检查逻辑失效了')
        self.assertEqual(
            offenders, [],
            '下拉触发器要能被辅助技术理解为可展开控件：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

    def test_dropdown_toggles_are_real_buttons(self):
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            builder = _parse(template.read_text(encoding='utf-8'))
            for node in _iter_nodes(builder.root):
                if node.attrs.get('data-bs-toggle') != 'dropdown':
                    continue
                if node.tag != 'button':
                    reason = f'用 {node.tag} 伪装按钮'
                elif node.attrs.get('type') != 'button':
                    reason = '缺少 type="button"'
                elif 'href' in node.attrs:
                    reason = '仍保留 href'
                elif 'role' in node.attrs:
                    reason = '按钮不需要 role="button"'
                else:
                    continue
                offenders.append(f'{relative}: {reason}')

        self.assertEqual(
            offenders, [],
            '以下下拉触发器应改为 <button type="button" ...>：\n' +
            '\n'.join('  ' + item for item in offenders),
        )


class DemoContentMixin:
    """一套够跑通主要页面的演示数据。

    每个字段都对应一个真实页面：没有 demand 就打不开求购详情，没有失物招领
    记录就打不开线索表单，没有订单就打不开交易详情，没有免费赠送商品就打不开
    领取申请队列。缺一项，那一类页面的语义检查就会静默失效——测试照样绿，
    只是那一页从此没人管。

    运营类页面还要一道权限：把它们单独放进 StaffPageSemanticsTests，
    由 is_staff 的账号渲染。混在同一个用例里会让普通用户视角的那半边
    永远渲染不出来。
    """

    STAFF = False
    password = 'semantics-password-123'

    def setUp(self):
        super().setUp()
        self.seller = User.objects.create_user('sem_seller', password=self.password)
        self.buyer = User.objects.create_user('sem_buyer', password=self.password)
        self.category = Category.objects.create(name='语义测试分类', description='守卫用')
        self.location = CampusLocation.objects.create(
            name='语义测试东门', building='东校区', address='图书馆一层东侧',
        )
        self.item = Item.objects.create(
            title='语义测试台灯', description='宿舍可用的暖光台灯', price='45.00',
            category=self.category, location=self.location, condition='9成新',
            seller=self.seller,
        )
        self.gift_item = Item.objects.create(
            title='语义测试英语教材', description='用完的教材', price='0.00',
            trade_mode='free', category=self.category, location=self.location,
            condition='有笔记', seller=self.seller,
        )
        self.demand = DemandPost.objects.create(
            requester=self.buyer, title='求购一盏台灯', description='宿舍床头用',
            category=self.category, location=self.location,
        )
        self.lost_found = LostFoundPost.objects.create(
            reporter=self.seller, post_type='lost', title='寻找一串钥匙',
            description='图书馆三楼', category=self.category,
            location=self.location, occurred_at=self.item.created_at,
        )
        # 登录用户自己发布的记录，用来渲染「收到的线索」和互助结果表单。
        self.owned_lost_found = LostFoundPost.objects.create(
            reporter=self.buyer, post_type='found', title='捡到一串钥匙',
            description='三楼自习区', category=self.category,
            location=self.location, occurred_at=self.item.created_at,
        )
        # 只有「已确认匹配」的响应才会在详情页渲染互助结果表单，
        # 少了这一条，表单标签那一类缺陷就静默漏过去了。
        DemandResponse.objects.create(
            demand=self.demand, item=self.item, responder=self.seller,
            message='我这盏台灯应该合适', status='accepted',
        )
        LostFoundLead.objects.create(
            post=self.owned_lost_found, respondent=self.seller,
            message='好像在三楼', status='accepted',
        )
        self.campaign = CampusCampaign.objects.create(
            title='语义测试专题', slug='semantics-smoke', description='守卫用专题',
            is_active=True,
        )
        self.order = Order.objects.create(
            item=self.item, buyer=self.buyer, seller=self.seller,
            agreed_price='45.00',
        )
        SavedSearch.objects.create(user=self.buyer, name='台灯关注')
        GiftApplication.objects.create(
            item=self.gift_item, applicant=self.buyer, applicant_note='想领取',
        )
        PrivateMessage.objects.create(
            sender=self.buyer, receiver=self.seller, item=self.item, content='还在吗',
        )
        # 订单推到已完成，评价表单才会出现在评价页；争议、面谈预约与异常
        # 挂在另一笔订单上，免得抢走 open_dispute / report_item 的无效提交用例。
        self.completed_order = Order.objects.create(
            item=self.item, buyer=self.buyer, seller=self.seller,
            agreed_price='45.00', status='completed',
        )
        # 一笔可以发起争议的订单：open_dispute 只接受 confirmed/meeting/completed/
        # borrowed/returned，且不能已有争议。self.order 是 pending、self.completed_order
        # 已经挂着 self.dispute，两个都进不去 GET 分支，争议表单模版于是一直落在
        # 渲染态检查之外。completed 不触发 item 上的活跃订单唯一约束。
        self.disputable_order = Order.objects.create(
            item=self.item, buyer=self.buyer, seller=self.seller,
            agreed_price='45.00', status='completed',
        )
        self.report = Report.objects.create(
            item=self.gift_item, reporter=self.buyer, reason='spam',
            detail='语义测试举报',
        )
        self.dispute = OrderDispute.objects.create(
            order=self.completed_order, opened_by=self.buyer, reason='mismatch',
            detail='语义测试争议',
        )
        review_start = timezone.now() + timedelta(days=1)
        self.appointment = MeetingAppointment.objects.create(
            order=self.completed_order, proposed_by=self.seller, location=self.location,
            start_at=review_start, end_at=review_start + timedelta(hours=1),
            status='confirmed',
        )
        self.incident = MeetingIncident.objects.create(
            appointment=self.appointment, reported_by=self.buyer, accused=self.seller,
            reason='no_show', detail='语义测试预约异常',
        )
        # 一条别人发布、当前用户还没提交过举报的记录：report_lost_found 的 GET 分支只有这种数据才渲染得出表单，
        # 否则视图会回到详情页，举报表单模板一直落在渲染态检查之外。
        self.unreported_lost_found = LostFoundPost.objects.create(
            reporter=self.seller, post_type='found', title='捞到一个耳机',
            description='教室后排底下', category=self.category,
            location=self.location, occurred_at=self.item.created_at,
        )

        self.lost_found_report = LostFoundReport.objects.create(
            post=self.lost_found, reporter=self.buyer, reason='impersonation',
            detail='语义测试举报',
        )
        if self.STAFF:
            self.buyer.is_staff = True
            self.buyer.save(update_fields=['is_staff'])
        self.client.force_login(self.buyer)
        # 批量补图队列是一份短生命周期的会话状态，没有它那一页只会 302 到
        # 「我的商品」，语义检查会静默少覆盖一个真实页面。
        session = self.client.session
        session[BULK_LISTING_IMAGE_QUEUE_SESSION_KEY] = {
            'seller_id': self.seller.id,
            'item_ids': [self.item.id],
            'published_at': timezone.now().isoformat(),
        }
        session.save()


class SemanticsChecksMixin:
    """六类语义断言，普通用户视角和运营视角共用同一套。"""

    # 默认不带参数；需要参数的路由在子类里覆盖。
    ARGS = {}

    def _url(self, label, name):
        args = self.ARGS.get(label, lambda self: [])(self)
        return reverse(name, args=args)

    def _seller_url(self, label, name):
        args = self.SELLER_ARGS.get(label, lambda self: [])(self)
        return reverse(name, args=args)

    def _rendered_pages(self, pages=None, as_user=None):
        for label, name in (self.PAGES if pages is None else pages):
            with self.subTest(page=label):
                if as_user is not None:
                    self.client.force_login(as_user)
                seller = getattr(self, 'seller', None)
                if as_user is not None and as_user is seller:
                    url = self._seller_url(label, name)
                else:
                    url = self._url(label, name)
                response = self.client.get(url)
                if response.status_code != 200:
                    # 需要特定权限或特定状态的页面交给对应的用例覆盖；
                    # 这里只对能渲染出来的页面负责。
                    continue
                yield label, name, response.content.decode('utf-8')

    def _assert_accessible_error_summary(self, label, response, field_id):
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        builder = _parse(html)
        summaries = [
            node for node in _iter_nodes(builder.root, {'div'})
            if 'data-form-error-summary' in node.attrs
        ]
        self.assertEqual(len(summaries), 1, f'{label} 缺少或重复渲染错误摘要')
        summary = summaries[0]
        self.assertEqual(summary.attrs.get('role'), 'alert')
        self.assertEqual(summary.attrs.get('tabindex'), '-1')
        summary_links = [
            link.attrs.get('href') for link in _iter_nodes(summary, {'a'})
        ]
        self.assertIn(f'#{field_id}', summary_links)
        self.assertIn(field_id, builder.by_id)
        duplicates, dangling = _id_reference_problems(html)
        self.assertEqual(duplicates, [])
        self.assertEqual(dangling, [])
        self.assertIn('aria-invalid="true"', html)
        field = builder.by_id.get(field_id)
        self.assertIsNotNone(field, f'{label} 缺少字段 #{field_id}')
        describedby = field.attrs.get('aria-describedby', '').split()
        self.assertIn(f'{field_id}_error', describedby)

    def test_pages_have_a_single_top_level_heading_without_skips(self):
        problems = []
        for label, name, html in self._rendered_pages():
            for problem in _heading_problems(html):
                problems.append('%s（%s）：%s' % (label, name, problem))
        self.assertEqual(problems, [], '\n'.join('  ' + item for item in problems))

    def test_form_controls_have_labels(self):
        problems = []
        for label, name, html in self._rendered_pages():
            unlabelled, _, _ = _semantics_problems(html)
            for item in unlabelled:
                problems.append('%s（%s）：%s 没有关联标签' % (label, name, item))
        self.assertEqual(problems, [], '\n'.join('  ' + item for item in problems))

    def test_interactive_elements_have_accessible_names(self):
        problems = []
        for label, name, html in self._rendered_pages():
            _, nameless, _ = _semantics_problems(html)
            for item in nameless:
                problems.append('%s（%s）：%s 没有可访问名称' % (label, name, item))
        self.assertEqual(problems, [], '\n'.join('  ' + item for item in problems))

    def test_images_declare_alt(self):
        problems = []
        for label, name, html in self._rendered_pages():
            _, _, altless = _semantics_problems(html)
            for item in altless:
                problems.append('%s（%s）：%s 缺少 alt' % (label, name, item))
        self.assertEqual(problems, [], '\n'.join('  ' + item for item in problems))

    def test_ids_are_unique_within_each_page(self):
        # 重复 id 不会让页面变形，但会让 label for / aria-labelledby /
        # document.getElementById 全部只命中第一个，用户点标签聚焦到别的控件上。
        problems = []
        for label, name, html in self._rendered_pages():
            duplicates, _ = _id_reference_problems(html)
            for item in duplicates:
                problems.append('%s（%s）：%s' % (label, name, item))
        self.assertEqual(
            problems, [], '以下页面存在重复 id：\n' + '\n'.join('  ' + item for item in problems))

    def test_id_references_resolve_to_real_elements(self):
        # for / aria-labelledby / aria-describedby 指向不存在的元素，等于把
        # 标签、分组名、帮助文字、错误提示全部对读屏软件藏了起来。Django 会按
        # auto_id 约定自动生成 aria-describedby，模板必须用同一套拼法给帮助
        # 文字和错误提示补上 id，否则整站表单的辅助信息都是悬空的。
        problems = []
        for label, name, html in self._rendered_pages():
            _, dangling = _id_reference_problems(html)
            for item in dangling:
                problems.append('%s（%s）：%s' % (label, name, item))
        self.assertEqual(
            problems, [], '以下页面的 id 引用悬空：\n' + '\n'.join('  ' + item for item in problems))

    def test_page_list_actually_renders_enough_pages(self):
        # 页面清单是会腐烂的：某个视图改了权限、改了参数，对应条目就会静默
        # 变成 302/403，上面的检查随之少覆盖一个页面，而没有人会注意到。
        # 这条给清单本身兜底——渲染不出来的条目必须一直维持在一个很低的比例。
        rendered = sum(1 for _ in self._rendered_pages())
        self.assertGreaterEqual(
            rendered, self.MIN_RENDERED,
            '只渲染出 %d 个页面（共 %d 个条目），页面清单可能已经腐烂，'
            '请核对 ARGS 与各视图的权限要求。' % (rendered, len(self.PAGES)),
        )


class RenderedPageSemanticsTests(SemanticsChecksMixin, DemoContentMixin, TestCase):
    """普通用户视角：登录后能走通的每一类页面。"""

    MIN_RENDERED = 48

    PAGES = (
        ('首页', 'home'),
        ('商品列表', 'item_list'),
        ('分类商品列表', 'item_list_by_category'),
        ('求购广场', 'demand_list'),
        ('我的求购', 'my_demands'),
        ('失物招领列表', 'lost_found_list'),
        ('我的失物招领', 'my_lost_found'),
        ('专题列表', 'campaign_list'),
        ('我的专题', 'my_campaigns'),
        ('商品详情', 'item_detail'),
        ('求购详情', 'demand_detail'),
        ('失物招领详情（发布者视角）', 'lost_found_detail'),
        ('失物招领详情（访客视角）', 'lost_found_detail'),
        ('发布商品', 'new_item'),
        ('发布失物招领', 'new_lost_found'),
        ('编辑失物招领', 'edit_lost_found'),
        ('发布求购', 'new_demand'),
        ('编辑求购', 'edit_demand'),
        ('批量创建商品', 'bulk_create_items'),
        ('举报商品', 'report_item'),
        ('发起交易', 'create_order'),
        ('专题详情', 'campaign_detail'),
        ('我的交易', 'my_orders'),
        ('交易详情', 'order_detail'),
        ('我的发布', 'my_items'),
        ('我的领取申请', 'my_gift_applications'),
        ('管理领取申请', 'manage_gift_applications'),
        ('收藏夹', 'favorite_list'),
        ('贡献中心', 'contribution_center'),
        ('循环影响力', 'circular_impact_report'),
        ('机会流', 'opportunity_feed'),
        ('浏览历史', 'browsing_history'),
        ('关注列表', 'saved_search_list'),
        ('消息中心', 'inbox'),
        ('发送消息', 'send_message_item'),
        ('会话', 'conversation'),
        ('我的申诉', 'moderation_appeals'),
        ('举报列表', 'my_reports'),
        ('通知列表', 'notification_list'),
        ('站内动态', 'activity_center'),
        ('通知偏好', 'notification_preferences'),
        ('账户中心', 'profile'),
        ('编辑资料', 'edit_profile'),
        ('公开档案', 'public_profile'),
        ('校园认证', 'campus_verification'),
        ('我的失物举报', 'my_lost_found_reports'),
        ('举报失物招领', 'report_lost_found'),
        ('评价订单', 'rate_order'),
        ('发起交易争议', 'open_dispute'),
        ('发送消息（无商品）', 'send_message'),
    )

    ARGS = {
        '评价订单': lambda self: [self.completed_order.id],
        '发起交易争议': lambda self: [self.disputable_order.id],
        '发送消息（无商品）': lambda self: [self.seller.id],
        '分类商品列表': lambda self: [self.category.id],
        '商品详情': lambda self: [self.item.id],
        '求购详情': lambda self: [self.demand.id],
        '失物招领详情（发布者视角）': lambda self: [self.owned_lost_found.id],
        '失物招领详情（访客视角）': lambda self: [self.lost_found.id],
        '举报失物招领': lambda self: [self.unreported_lost_found.id],
        '编辑失物招领': lambda self: [self.owned_lost_found.id],
        '编辑求购': lambda self: [self.demand.id],
        '举报商品': lambda self: [self.item.id],
        '发起交易': lambda self: [self.item.id],
        '专题详情': lambda self: [self.campaign.slug],
        '交易详情': lambda self: [self.order.id],
        '管理领取申请': lambda self: [self.gift_item.id],
        '发送消息': lambda self: [self.seller.id, self.item.id],
        '会话': lambda self: [self.seller.id],
        '公开档案': lambda self: [self.seller.id],
        '求购详情（卖家视角）': lambda self: [self.demand.id],
    }

    # 求购详情页有两套表单：一套给求购发布者（互助结果反馈），一套给手里有
    # 匹配商品的卖家（「用这件商品响应」）。上面那张清单统一以发布者身份登录，
    # 卖家那套表单永远渲染不出来，所以单独列一份、单独登录取证。
    SELLER_PAGES = (
        ('求购详情（卖家视角）', 'demand_detail'),
        ('编辑商品', 'edit_item'),
        ('删除商品', 'delete_item'),
        ('标记已售', 'mark_sold'),
        ('批量补图', 'bulk_listing_image_queue'),
    )

    SELLER_ARGS = {
        '求购详情（卖家视角）': lambda self: [self.demand.id],
        '编辑商品': lambda self: [self.item.id],
        '删除商品': lambda self: [self.item.id],
        '标记已售': lambda self: [self.item.id],
    }

    def test_invalid_forms_focus_an_accessible_error_summary(self):
        # GET 页面没有错误态，BoundField 不会输出 aria-invalid / aria-describedby。
        # 这里专门提交无效数据，守住「页面重新渲染后，错误能被读屏和键盘用户找到」
        # 这条路径：摘要可聚焦、链接能落到具体字段、字段引用的 id 都真实存在。
        self.order.status = 'completed'
        self.order.save(update_fields=['status'])
        cases = (
            (
                '举报商品',
                self.client.post(reverse('report_item', args=[self.item.id]), {}),
                'id_reason',
            ),
            (
                '发起交易',
                self.client.post(
                    reverse('create_order', args=[self.item.id]),
                    {'meeting_location': 999999, 'buyer_note': ''},
                ),
                'id_meeting_location',
            ),
            (
                '交易争议',
                self.client.post(reverse('open_dispute', args=[self.order.id]), {}),
                'id_reason',
            ),
            (
                '交易评价',
                self.client.post(reverse('rate_order', args=[self.order.id]), {}),
                'id_score',
            ),
            (
                '通知偏好',
                self.client.post(
                    reverse('notification_preferences'),
                    {'quiet_hours_start': 'not-a-time', 'quiet_hours_end': '08:00'},
                ),
                'id_quiet_hours_start',
            ),
            (
                '编辑资料',
                self.client.post(
                    reverse('edit_profile'),
                    {'username': '', 'email': 'semantics@example.com'},
                ),
                'id_username',
            ),
            (
                '校园认证',
                self.client.post(
                    reverse('campus_verification'),
                    {'campus_email': 'not-an-email'},
                ),
                'id_campus_email',
            ),
            (
                '发布商品',
                self.client.post(reverse('new_item'), {}),
                'id_title',
            ),
            (
                '发布求购',
                self.client.post(reverse('new_demand'), {}),
                'id_title',
            ),
            (
                '发布失物招领',
                self.client.post(reverse('new_lost_found'), {}),
                'id_title',
            ),
            (
                '发送消息',
                self.client.post(
                    reverse('send_message_item', args=[self.seller.id, self.item.id]),
                    {},
                ),
                'id_content',
            ),
            (
                '会话内发送消息',
                self.client.post(reverse('conversation', args=[self.seller.id]), {}),
                'id_content',
            ),
            (
                '提交失物招领线索',
                self.client.post(
                    reverse('submit_lost_found_lead', args=[self.lost_found.id]),
                    {},
                ),
                'id_message',
            ),
            (
                '批量发布商品',
                self.client.post(
                    reverse('bulk_create_items'),
                    {
                        'form-TOTAL_FORMS': '5',
                        'form-INITIAL_FORMS': '0',
                        'form-MAX_NUM_FORMS': '20',
                    },
                ),
                'id_category',
            ),
            (
                '批量发布商品（行内字段错误）',
                self.client.post(
                    reverse('bulk_create_items'),
                    {
                        'form-TOTAL_FORMS': '2',
                        'form-INITIAL_FORMS': '0',
                        'form-MAX_NUM_FORMS': '20',
                        'category': str(self.category.id),
                        'form-0-title': '摘要里的第一行',
                        'form-0-trade_mode': 'sale',
                        'form-0-description': '',
                        'form-0-price': '',
                        'form-0-condition': '',
                    },
                ),
                'id_form-0-description',
            ),
            (
                '编辑求购',
                self.client.post(reverse('edit_demand', args=[self.demand.id]), {}),
                'id_title',
            ),
            (
                '编辑失物招领',
                self.client.post(
                    reverse('edit_lost_found', args=[self.owned_lost_found.id]), {},
                ),
                'id_title',
            ),
            (
                '举报失物招领',
                self.client.post(
                    reverse('report_lost_found', args=[self.unreported_lost_found.id]),
                    {},
                ),
                'id_reason',
            ),
            (
                '给用户发私信（无商品）',
                self.client.post(reverse('send_message', args=[self.seller.id]), {}),
                'id_content',
            ),
        )

        for label, response, field_id in cases:
            with self.subTest(page=label):
                self._assert_accessible_error_summary(label, response, field_id)

    def test_seller_side_item_form_focuses_an_accessible_error_summary(self):
        # 编辑商品只有卖家能打开：买家登录时只会拿到 302，
        # 所以这条用例必须切到卖家身份再发一次无效 POST，
        # 否则断言会落在一个重定向上，看起来像“通过”。
        self.client.force_login(self.seller)
        cases = (
            (
                '编辑商品',
                self.client.post(reverse('edit_item', args=[self.item.id]), {}),
                'id_title',
            ),
        )
        for label, response, field_id in cases:
            with self.subTest(page=label):
                self._assert_accessible_error_summary(label, response, field_id)

    def test_lost_found_lead_get_renders_an_untouched_form(self):
        # 「提交线索」在失物招领详情页上是一条普通 <a href> 链接，用户点进来时
        # request.POST 是空的。以前视图无条件把表单绑到 request.POST 上，空数据等于
        # 「已提交但必填项全空」，页面一打开就是 aria-invalid + 错误摘要，
        # 读屏软件先念一遍错误才念到表单本身。这里同时守住两个方向：
        # GET 给出的必须是干净的未绑定表单，POST 空数据仍然要报错。
        response = self.client.get(
            reverse('submit_lost_found_lead', args=[self.lost_found.id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertNotIn('aria-invalid', html)
        self.assertNotIn('data-form-error-summary', html)
        unlabelled, nameless, altless = _semantics_problems(html)
        self.assertEqual(unlabelled, [])
        self.assertEqual(nameless, [])
        self.assertEqual(altless, [])
        duplicates, dangling = _id_reference_problems(html)
        self.assertEqual(duplicates, [])
        self.assertEqual(dangling, [])
        self.assertEqual(_heading_problems(html), [])

        # 反向：不能为了修好 GET 把空提交的校验一起关掉。
        before = LostFoundLead.objects.count()
        invalid = self.client.post(
            reverse('submit_lost_found_lead', args=[self.lost_found.id]), {})
        self.assertEqual(invalid.status_code, 200)
        invalid_html = invalid.content.decode('utf-8')
        self.assertIn('aria-invalid="true"', invalid_html)
        self.assertIn('data-form-error-summary', invalid_html)
        self.assertEqual(LostFoundLead.objects.count(), before)

    def test_public_account_forms_focus_an_accessible_error_summary(self):
        # 登录和注册没有现成的登录态，单独跑无效提交，避免被上面的页面清单漏掉。
        self.client.logout()
        cases = (
            ('登录', self.client.post(reverse('login'), {}), 'id_username'),
            ('注册', self.client.post(reverse('register'), {}), 'id_username'),
        )
        for label, response, field_id in cases:
            with self.subTest(page=label):
                self._assert_accessible_error_summary(label, response, field_id)

    def test_decorative_placeholder_images_are_not_read_as_content(self):
        # 无图商品的占位图必须是装饰性的（alt=""），同时给包着它的链接补上
        # aria-label。否则读屏软件会把「暂无图片」当成链接名称读出来，
        # 用户听到的是四个字，而不是商品名。
        response = self.client.get(reverse('item_list'))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertNotIn('alt="暂无图片"', html)
        self.assertIn('aria-label="查看 语义测试台灯 的详情"', html)

    def test_seller_owned_pages_pass_every_semantics_check(self):
        # 编辑商品、删除商品、标记已售、批量补图只对发布者本人渲染，主清单以
        # 买家身份登录时它们全是 302，于是长期落在六类断言之外——这些页面烂掉
        # 了也没有人会收到通知。这里单独以卖家身份把同一套检查跑一遍。
        problems = []
        pages = self._rendered_pages(self.SELLER_PAGES, as_user=self.seller)
        for label, name, html in pages:
            unlabelled, nameless, altless = _semantics_problems(html)
            for item in unlabelled:
                problems.append('%s（%s）：%s 没有关联标签' % (label, name, item))
            for item in nameless:
                problems.append('%s（%s）：%s 没有可访问名称' % (label, name, item))
            for item in altless:
                problems.append('%s（%s）：%s 缺少 alt' % (label, name, item))
            for problem in _heading_problems(html):
                problems.append('%s（%s）：%s' % (label, name, problem))
            duplicates, dangling = _id_reference_problems(html)
            for item in duplicates:
                problems.append('%s（%s）：重复 id %s' % (label, name, item))
            for item in dangling:
                problems.append('%s（%s）：id 引用悬空 %s' % (label, name, item))
        self.assertEqual(problems, [], '\n'.join('  ' + item for item in problems))

    def test_seller_side_demand_forms_are_labelled_and_named(self):
        # 见 SELLER_PAGES 上的说明：这个表单只对「拥有匹配商品、且还没响应过这条
        # 求购」的卖家出现。少了这条用例，它的标签关联坏了也没人知道。
        problems = []
        for label, name, html in self._rendered_pages(self.SELLER_PAGES, as_user=self.seller):
            unlabelled, nameless, altless = _semantics_problems(html)
            for item in unlabelled:
                problems.append('%s（%s）：%s 没有关联标签' % (label, name, item))
            for item in nameless:
                problems.append('%s（%s）：%s 没有可访问名称' % (label, name, item))
            for item in altless:
                problems.append('%s（%s）：%s 缺少 alt' % (label, name, item))
        self.assertEqual(problems, [], '\n'.join('  ' + item for item in problems))

        response = self.client.get(
            reverse('demand_detail', args=[self.demand.id]))
        self.assertIn('<label for="id_message"', response.content.decode('utf-8'))


class NavigationSemanticsTests(DemoContentMixin, TestCase):
    """Global navigation must identify the current section and remain skippable."""

    CASES = (
        ('首页', 'home', (), '首页'),
        ('商品列表', 'item_list', (), '发现好物'),
        ('商品搜索结果', 'search_items', (), '发现好物'),
        ('商品详情', 'item_detail', ('item',), '发现好物'),
        ('求购详情', 'demand_detail', ('demand',), '求购广场'),
        ('失物招领详情', 'lost_found_detail', ('lost_found',), '失物招领'),
        ('机会流', 'opportunity_feed', (), '互助机会'),
        ('专题详情', 'campaign_detail', ('campaign',), '校园专题'),
        ('账户中心', 'profile', (), None),
    )

    def _url(self, name, args):
        values = [getattr(self, attr).id if attr != 'campaign' else self.campaign.slug for attr in args]
        return reverse(name, args=values)

    def test_skip_link_targets_a_focusable_main_region(self):
        response = self.client.get(reverse('home'))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        builder = _parse(html)

        first_link = next(_iter_nodes(builder.root, {'a'}))
        self.assertIn('skip-link', first_link.attrs.get('class', '').split())
        self.assertEqual(first_link.attrs.get('href'), '#main-content')

        main = builder.by_id.get('main-content')
        self.assertIsNotNone(main, '<main> 必须提供 #main-content 跳转目标')
        self.assertEqual(main.tag, 'main')
        self.assertEqual(main.attrs.get('tabindex'), '-1')

    def test_mobile_nav_toggle_has_stable_name_and_collapse_state(self):
        response = self.client.get(reverse('home'))

        builder = _parse(response.content.decode('utf-8'))
        toggles = [
            node for node in _iter_nodes(builder.root, {'button'})
            if node.attrs.get('data-bs-toggle') == 'collapse'
        ]
        self.assertEqual(len(toggles), 1)
        toggle = toggles[0]
        self.assertEqual(toggle.attrs.get('aria-controls'), 'mainNav')
        self.assertEqual(toggle.attrs.get('aria-expanded'), 'false')
        self.assertEqual(toggle.attrs.get('aria-label'), '主导航菜单')

    def test_only_the_matching_top_level_section_is_marked_current(self):
        problems = []
        for label, name, args, expected in self.CASES:
            with self.subTest(page=label):
                url = self._url(name, args)
                response = self.client.get(
                    url, {'q': '台灯'} if name == 'search_items' else None, follow=True,
                )
                self.assertEqual(response.status_code, 200, '%s 未能渲染' % label)
                actual = _nav_current_labels(response.content.decode('utf-8'))
                wanted = [] if expected is None else [expected]
                if actual != wanted:
                    problems.append('%s：期望 %r，实际 %r' % (label, wanted, actual))
        self.assertEqual(problems, [], '\n'.join('  ' + item for item in problems))


class SearchComboboxSemanticsTests(SimpleTestCase):
    """全局搜索的自动补全必须保持完整组合框语义。

    搜索框不只是普通输入框：它通过 JS 打开一个建议弹层。没有
    role="combobox"，读屏软件不知道状态会变化；没有 aria-controls，
    输入框和 listbox 脱节；没有初始 aria-expanded，第一次聚焦时无法
    告诉用户弹层是关闭的。这里直接锁定模板源里的基础契约。
    """

    def _combobox(self):
        builder = _parse((TEMPLATES_DIR / 'base.html').read_text(encoding='utf-8'))
        inputs = [
            node for node in _iter_nodes(builder.root, {'input'})
            if node.attrs.get('role') == 'combobox'
        ]
        self.assertEqual(len(inputs), 1, '全局搜索应只有一个组合框输入')
        return builder, inputs[0]

    def test_search_input_has_combobox_state_and_a_real_popup(self):
        builder, node = self._combobox()
        self.assertEqual(node.attrs.get('type'), 'search')
        self.assertEqual(node.attrs.get('aria-label'), '搜索商品')
        self.assertEqual(node.attrs.get('aria-autocomplete'), 'list')
        self.assertEqual(node.attrs.get('aria-expanded'), 'false')

        controls = node.attrs.get('aria-controls')
        self.assertEqual(controls, 'search-suggestions')
        menu = builder.by_id.get(controls)
        self.assertIsNotNone(menu, '组合框必须指向真实的建议弹层')
        self.assertEqual(menu.attrs.get('role'), 'listbox')
        self.assertEqual(menu.attrs.get('aria-label'), '搜索建议')
        self.assertIn('hidden', menu.attrs)

    def test_search_suggestion_script_maintains_option_semantics(self):
        script = (PROJECT_ROOT / 'static' / 'js' / 'main.js').read_text(encoding='utf-8')
        self.assertIn("setAttribute('role', 'option')", script)
        self.assertIn("setAttribute('aria-selected', selected ? 'true' : 'false')", script)
        self.assertIn("setAttribute('aria-activedescendant', optionNodes[index].id)", script)


class MailboxTabSemanticsTests(SimpleTestCase):
    """收件箱的 Bootstrap 标签页必须保持完整 ARIA tabs 语义。

    标签页切换视觉上是普通导航，但对辅助技术来说是一组状态控件。只有
    role="tab" 还不够：用户第一次听到控件时需要知道谁处于选中状态，
    激活态也应决定键盘聚焦位置；没有 aria-controls，标签和随后的面板
    会失去关联。
    """

    TEMPLATE = TEMPLATES_DIR / 'chat_messages' / 'inbox.html'

    def _tab_parts(self):
        builder = _parse(self.TEMPLATE.read_text(encoding='utf-8'))
        tablists = [
            node for node in _iter_nodes(builder.root)
            if node.attrs.get('role') == 'tablist'
        ]
        tabs = [
            node for node in _iter_nodes(builder.root)
            if node.attrs.get('role') == 'tab'
        ]
        panels = [
            node for node in _iter_nodes(builder.root)
            if node.attrs.get('role') == 'tabpanel'
        ]
        self.assertEqual(len(tablists), 1, '收件箱应只有一组标签页')
        self.assertEqual(len(tabs), 2, '收件箱应包含收件与发件两个标签')
        self.assertEqual(len(panels), 2, '每个标签都必须有对应面板')
        return builder, tablists[0], tabs, panels

    def test_tablist_is_named_and_tabs_expose_selection_state(self):
        builder, tablist, tabs, _ = self._tab_parts()
        self.assertTrue(tablist.attrs.get('aria-label', '').strip())
        for tab in tabs:
            self.assertEqual(tab.attrs.get('type'), 'button')
            self.assertTrue(_accessible_name(tab, builder.by_id).strip())
            self.assertIn(tab.attrs.get('aria-selected'), {'true', 'false'})
            self.assertIn(tab.attrs.get('tabindex'), {'0', '-1'})

        selected = [
            tab for tab in tabs if tab.attrs.get('aria-selected') == 'true'
        ]
        self.assertEqual(
            len(selected), 1, '标签页必须恰好有一个初始选中态')
        self.assertEqual(selected[0].attrs.get('tabindex'), '0')
        self.assertIn('active', (selected[0].attrs.get('class') or '').split())

    def test_tabs_and_panels_reference_each_other(self):
        builder, _, tabs, panels = self._tab_parts()
        for tab in tabs:
            controls = tab.attrs.get('aria-controls')
            panel = builder.by_id.get(controls)
            self.assertIsNotNone(panel, f'aria-controls 目标 #{controls} 不存在')
            self.assertEqual(panel.attrs.get('role'), 'tabpanel')
            self.assertEqual(panel.attrs.get('aria-labelledby'), tab.attrs.get('id'))

        labelled_tabs = {
            panel.attrs.get('aria-labelledby') for panel in panels
        }
        self.assertEqual(
            labelled_tabs, {tab.attrs.get('id') for tab in tabs},
            '面板的 aria-labelledby 必须和所有标签一一对应')


class DeferredSectionRetrySemanticsTests(SimpleTestCase):
    """懒加载分区失败后的重试入口不能只支持鼠标。"""

    SCRIPT = PROJECT_ROOT / 'static' / 'js' / 'main.js'

    def _script(self):
        return self.SCRIPT.read_text(encoding='utf-8')

    def test_failed_section_exposes_a_named_keyboard_control(self):
        script = self._script()
        for expected in (
            "section.setAttribute('role', 'button')",
            "section.setAttribute('tabindex', '0')",
            "section.setAttribute('aria-label', '重新加载这个分区')",
            "section.addEventListener('keydown', retryOnce)",
        ):
            self.assertIn(expected, script)

    def test_retry_accepts_enter_and_space(self):
        script = self._script()
        self.assertIn("event.key === 'Enter'", script)
        self.assertIn("event.key === ' '", script)
        self.assertIn('event.preventDefault()', script)

    def test_retry_semantics_are_removed_while_loading_and_on_success(self):
        script = self._script()
        for expected in (
            "section.removeAttribute('role')",
            "section.removeAttribute('tabindex')",
            "section.removeAttribute('aria-label')",
        ):
            self.assertEqual(script.count(expected), 2, expected)


class StaffPageSemanticsTests(SemanticsChecksMixin, DemoContentMixin, TestCase):
    """运营视角：内容审核队列、治理工作台、运营看板、搜索洞察。

    这几个页面承载了全站最多的表格和筛选器，也是 Bootstrap 默认样式残留最久的
    地方。它们的 DOM 最复杂，恰恰最需要语义守卫。
    """

    STAFF = True
    MIN_RENDERED = 12

    PAGES = (
        ('内容审核队列', 'moderation_queue'),
        ('我的申诉', 'moderation_appeals'),
        ('举报记录', 'report_list'),
        ('争议列表', 'dispute_list'),
        ('治理工作台', 'governance_workbench'),
        ('运营看板', 'operations_dashboard'),
        ('搜索洞察', 'search_insights'),
        ('失物举报记录', 'lost_found_report_list'),
        ('失物举报审核', 'review_lost_found_report'),
        ('举报审核', 'review_report'),
        ('争议处理', 'resolve_dispute'),
        ('预约异常处理', 'review_meeting_incident'),
    )

    ARGS = {
        '失物举报审核': lambda self: [self.lost_found_report.id],
        '举报审核': lambda self: [self.report.id],
        '争议处理': lambda self: [self.dispute.id],
        '预约异常处理': lambda self: [self.incident.id],
    }

    def test_governance_review_forms_focus_an_accessible_error_summary(self):
        # 三类治理队列共用同一套处置形态：先看上下文，再提交结论和说明。
        # 这些页面过去只有字段旁的小字错误，键盘和读屏用户重新回到页面时
        # 找不到错误入口；这里用真实无效 POST 守住共享摘要与字段关联。
        report = Report.objects.create(
            item=self.item,
            reporter=self.buyer,
            reason='spam',
            detail='语义测试举报',
        )
        dispute = OrderDispute.objects.create(
            order=self.order,
            opened_by=self.buyer,
            reason='mismatch',
            detail='语义测试争议',
        )
        start_at = timezone.now() + timedelta(days=1)
        appointment = MeetingAppointment.objects.create(
            order=self.order,
            proposed_by=self.seller,
            location=self.location,
            start_at=start_at,
            end_at=start_at + timedelta(hours=1),
            status='confirmed',
        )
        incident = MeetingIncident.objects.create(
            appointment=appointment,
            reported_by=self.buyer,
            accused=self.seller,
            reason='no_show',
            detail='语义测试预约异常',
        )
        cases = (
            (
                '举报审核',
                self.client.post(reverse('review_report', args=[report.id]), {}),
                'id_status',
            ),
            (
                '争议处理',
                self.client.post(reverse('resolve_dispute', args=[dispute.id]), {}),
                'id_status',
            ),
            (
                '预约异常处理',
                self.client.post(
                    reverse('review_meeting_incident', args=[incident.id]), {},
                ),
                'id_status',
            ),
            (
                '审核失物举报',
                self.client.post(
                    reverse(
                        'review_lost_found_report', args=[self.lost_found_report.id],
                    ),
                    {},
                ),
                'id_status',
            ),
        )
        for label, response, field_id in cases:
            with self.subTest(page=label):
                self._assert_accessible_error_summary(label, response, field_id)


class AnonymousPageSemanticsTests(SemanticsChecksMixin, TestCase):
    """未登录视角：注册、登录、退出。

    这三个页面是每天被最多新用户看到的入口，却也是唯一一批 DemoContentMixin
    "一登录就关在门外"的页面；之前只有无效 POST 被覆盖，GET 的结构没人管。
    """

    MIN_RENDERED = 3

    PAGES = (
        ('注册', 'register'),
        ('登录', 'login'),
        ('退出', 'logout'),
    )

    def setUp(self):
        super().setUp()
        self.client.logout()


class TouchTargetTests(SimpleTestCase):
    """导航链接要够到 24x24 的最小触控目标。

    这是 WCAG 2.2 的 2.5.8（AA）。导航是唯一出现在每一页上的交互元素，
    它点不中比内容页里某个按钮点不中更难绕开——用户每一页都要先过这一关。

    直接量元素尺寸要起浏览器，代价和收益不成比例；这里改成约束样式表：
    基准规则（不在 @media 里的那条）必须显式给出不小于 24px 的最小触控尺寸。
    媒体查询里只覆盖间距和字号，min-height / min-width 会从基准规则继承下来，
    所以只查基准规则就够。显式写出来的好处是，以后谁想调密一点，
    必须先看见这条底线，而不是把它悄悄抹掉。
    """

    NAV_LINK_RULE = re.compile(r'\.site-nav \.navbar-nav \.nav-link\s*\{([^}]*)\}')
    MIN_TOUCH_PX = 24
    AT_RULE = re.compile(r'@[^{]*\{')
    STYLESHEET = PROJECT_ROOT / 'static' / 'css' / 'style.css'

    @classmethod
    def _base_css(cls):
        """剥掉所有 @media / @supports / @keyframes 块，只留基准规则。"""
        css = cls.STYLESHEET.read_text(encoding='utf-8')
        kept = []
        cursor = 0
        while True:
            match = cls.AT_RULE.search(css, cursor)
            if match is None:
                kept.append(css[cursor:])
                return ''.join(kept)
            kept.append(css[cursor:match.start()])
            depth = 1
            index = match.end()
            while index < len(css) and depth:
                if css[index] == '{':
                    depth += 1
                elif css[index] == '}':
                    depth -= 1
                index += 1
            cursor = index

    def _declarations(self, body):
        return dict(
            (name.strip(), value.strip())
            for name, _, value in (
                part.partition(':') for part in body.split(';') if ':' in part
            )
        )

    def _pixels(self, value):
        match = re.fullmatch(r'([0-9]*\.?[0-9]+)px', value.strip())
        return float(match.group(1)) if match else None

    def test_base_nav_rule_declares_a_minimum_touch_target(self):
        rules = self.NAV_LINK_RULE.findall(self._base_css())
        self.assertEqual(
            len(rules), 1,
            '基准规则里应该恰好有一条 .site-nav .navbar-nav .nav-link，实际 %d 条' % len(rules))

        declarations = self._declarations(rules[0])
        offenders = []
        for side in ('min-height', 'min-width'):
            value = declarations.get(side)
            if value is None:
                offenders.append('缺少 %s' % side)
                continue
            pixels = self._pixels(value)
            if pixels is None or pixels < self.MIN_TOUCH_PX:
                offenders.append('%s: %s 小于 %dpx' % (side, value, self.MIN_TOUCH_PX))

        self.assertEqual(
            offenders, [],
            '导航链接够不到最小触控目标（WCAG 2.5.8）：\n'
            + '\n'.join('  ' + item for item in offenders),
        )


class ProgressBarAccessibleValueTests(SimpleTestCase):
    """进度条必须读得出名称和人类可理解的比例。

    aria-valuenow 里的原始数值在不同组件里含义不同，读屏软件也不一定
    统一播报百分比。这里要求每个 progressbar 都有名称和 aria-valuetext：
    贡献进度读“40%”，补图进度读“3 件已完成，2 件待补图”。静态扫模板
    可以覆盖空数据、他人视角和运营分支，避免只测到当前登录用户能看到的
    一两条进度条。
    """

    TAG = re.compile(r'<\w+\b[^>]*>', re.I)
    ROLE = re.compile(r'\brole=["\']progressbar["\']', re.I)
    NAME = re.compile(r'\b(aria-label|aria-labelledby)=["\']([^"\']+)["\']', re.I)
    VALUE_NOW = re.compile(r'\baria-valuenow=["\']([^"\']+)["\']', re.I)
    VALUE_TEXT = re.compile(r'\baria-valuetext=["\']([^"\']+)["\']', re.I)

    def test_every_progressbar_has_name_value_and_human_value_text(self):
        offenders = []
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = template.read_text(encoding='utf-8')
            for match in self.TAG.finditer(text):
                tag = match.group(0)
                if not self.ROLE.search(tag):
                    continue
                line = text.count('\n', 0, match.start()) + 1
                missing = []
                if not self.NAME.search(tag):
                    missing.append('aria-label/aria-labelledby')
                if not self.VALUE_NOW.search(tag):
                    missing.append('aria-valuenow')
                if not self.VALUE_TEXT.search(tag):
                    missing.append('aria-valuetext')
                if missing:
                    offenders.append('%s:%d 缺少 %s' % (
                        relative, line, '、'.join(missing)))

        self.assertEqual(
            offenders, [],
            '进度条对辅助技术不可理解：\n' + '\n'.join('  ' + item for item in offenders),
        )


class DecorativeIconSemanticsTests(SimpleTestCase):
    """Bootstrap 图标只负责视觉，不向辅助技术暴露假名称。

    图标字体的字符会被读屏软件念成无意义的字形名，或者像正文一样制造噪声。
    语义必须放在可见文本、aria-label 或父级控件上；图标本身用
    aria-hidden="true" 明确排除。静态扫描所有模板源，可以覆盖循环、空状态和
    渲染态演示数据碰不到的分支；JS 生成的 DOM 也要扫，否则搜索建议和未读
    提醒会绕过模板契约。
    """

    TAG = re.compile(r'<\w+\b[^>]*>', re.I)
    CLASS = re.compile(r'\bclass=["\']([^"\']*)["\']', re.I)
    HIDDEN = re.compile(r'\baria-hidden=["\']([^"\']*)["\']', re.I)

    def _is_bootstrap_icon(self, class_value):
        return any(item == 'bi' or item.startswith('bi-')
                   for item in re.split(r'\s+', class_value.strip()))

    def test_bootstrap_icons_are_marked_decorative(self):
        offenders = []
        total = 0
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = template.read_text(encoding='utf-8')
            for match in self.TAG.finditer(text):
                class_match = self.CLASS.search(match.group(0))
                if not class_match or not self._is_bootstrap_icon(class_match.group(1)):
                    continue
                total += 1
                hidden = self.HIDDEN.search(match.group(0))
                if not hidden or hidden.group(1).strip().lower() != 'true':
                    line = text.count('\n', 0, match.start()) + 1
                    offenders.append('%s:%d 的 Bootstrap 图标缺 aria-hidden="true"' % (
                        relative, line))

        self.assertGreater(total, 0, '没有扫到 Bootstrap 图标，检查逻辑失效了')
        self.assertEqual(
            offenders, [],
            '装饰图标会污染可访问性树：\n' + '\n'.join('  ' + item for item in offenders),
        )


    def test_js_generated_bootstrap_icons_are_marked_decorative(self):
        """模板里标得再全，也不能让 JS 拼出的动态图标绕过同一条规则。"""
        offenders = []
        total = 0
        for script in sorted((PROJECT_ROOT / 'static' / 'js').glob('*.js')):
            relative = script.relative_to(PROJECT_ROOT).as_posix()
            text = script.read_text(encoding='utf-8')
            for match in self.TAG.finditer(text):
                class_match = self.CLASS.search(match.group(0))
                if not class_match or not self._is_bootstrap_icon(class_match.group(1)):
                    continue
                total += 1
                hidden = self.HIDDEN.search(match.group(0))
                if not hidden or hidden.group(1).strip().lower() != 'true':
                    line = text.count('\n', 0, match.start()) + 1
                    offenders.append('%s:%d 的动态 Bootstrap 图标缺 aria-hidden="true"' % (
                        relative, line))

        self.assertGreater(total, 0, '没有扫到 JS 生成的 Bootstrap 图标，检查逻辑失效了')
        self.assertEqual(
            offenders, [],
            '动态生成的装饰图标也会进入可访问性树：\n'
            + '\n'.join('  ' + item for item in offenders),
        )


class TableAccessibleNameTests(SimpleTestCase):
    """每张表都要有可访问名称：读屏软件进表之前，先得知道这是哪张表。

    为什么是静态扫而不是渲染：全站三百多张表里运营看板占了大半，而那些表
    大量挂在 {% if has_data %} / {% for row in ... %} 上。渲染态检查只能点亮
    演示数据恰好命中的一百多张，剩下的全在空状态、他人视角和没数据的分支里
    ——偏偏这些分支上线配上数据就是残废页面。只有扫模板源才全覆盖。

    三种命名手段都算过，各有分工：

      * <caption class="visually-hidden">  首选。语义原生，不依赖 ARIA，
        自包含不需要协调 id，也没有重复 id 的风险。Bootstrap 专门给 caption
        开了口子（只有 .visually-hidden:not(caption) 才绝对定位），所以视觉
        隐藏不会把表格布局带崩。
      * aria-label                         可行，但和 caption 是二选一，
        两处都要维护，没有必要。
      * aria-labelledby                    只留给标题本身是模板表达式的循环
        表格：每组的标题由 {{ group.kind_label }} 之类拼出来，写死的 caption
        要么和可见标题对不上，要么退化成「第一组 / 第二组」。直接引用可见
        标题，文案只有一份，不会漂。

    另外守两条容易坏的边界：caption 必须是 table 的第一个子元素（前面混进
    文本，浏览器会把文本连同 caption 一起丢掉），以及 caption 不能是空的。
    """

    TABLE = re.compile(r'<table\b[^>]*>', re.I)
    CAPTION = re.compile(r'^(\s*)<caption\b[^>]*>(.*?)</caption>', re.S | re.I)
    ARIA_NAME = re.compile(r'''\b(aria-label|aria-labelledby)=["']([^"']*)["']''', re.I)
    HTML_COMMENT = re.compile(r'<!--.*?-->', re.S)
    TAGSUB = re.compile(r'<[^>]+>')

    def _sources(self):
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = self.HTML_COMMENT.sub(' ', template.read_text(encoding='utf-8'))
            yield relative, text

    def test_every_table_has_an_accessible_name(self):
        offenders = []
        total = 0
        for relative, text in self._sources():
            for match in self.TABLE.finditer(text):
                total += 1
                caption = self.CAPTION.match(text[match.end():])
                if caption:
                    leading = caption.group(1)
                    if leading.strip():
                        # 非空白文本会被浏览器连同 caption 一起从表里丢掉，
                        # 只有空白（换行缩进）是安全的。
                        offenders.append('%s：caption 前面有文本 %r'
                                         % (relative, leading[:40]))
                        continue
                    inner = caption.group(2)
                    visible = re.sub(r'\s+', ' ', self.TAGSUB.sub('', inner)).strip()
                    if not visible and '{{' not in inner and '{%' not in inner:
                        offenders.append('%s：caption 是空的' % relative)
                    continue
                names = dict(
                    (name.lower(), value)
                    for name, value in self.ARIA_NAME.findall(match.group(0))
                )
                if not (names.get('aria-label') or '').strip() \
                        and not (names.get('aria-labelledby') or '').strip():
                    offenders.append('%s：表格没有可访问名称 %s'
                                     % (relative, match.group(0)[:80]))

        self.assertGreater(total, 0, '一张表都没扫到，正则大概失效了')
        self.assertEqual(
            offenders, [],
            '以下表格读屏软件读不出是什么表（WCAG 1.3.1 / 4.1.2）：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

    def test_captions_are_hidden_without_being_removed(self):
        """caption 必须挂 visually-hidden，不能把表格顶出可见文字。

        运营看板一屏三十个面板，caption 一旦可见就会在每张表上方多出一行，
        页面节奏全乱。反过来，用 style="display:none" 之类的土办法隐藏，
        读屏软件也会一起忽略掉，等于没写。
        """
        offenders = []
        for relative, text in self._sources():
            for match in re.finditer(r'<caption\b([^>]*)>', text, re.I):
                if 'visually-hidden' not in match.group(1):
                    offenders.append('%s：<caption%s>' % (relative, match.group(1)[:60]))

        self.assertEqual(
            offenders, [],
            'caption 要加 visually-hidden；display:none 不行，读屏软件会一起忽略：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

class PaginationAccessibleNameTests(SimpleTestCase):
    """分页链接要读得出名字，当前页还要标明 aria-current。

    分页器是「一个图标或一串数字」的组合，天生缺可访问名称：翻页按钮里只有
    一个 <i class="bi">，读屏软件念出来就是一句干巴巴的「链接」，听不出是上一页
    还是下一页。同页出现多个分页器时更糟——收件箱页同时有「收到的消息」和
    「发出的消息」两个分页器，四个图标链接在辅助技术里长得完全一样。

    这不是假想。templates/chat_messages/inbox.html 的四个翻页链接就是这么裸奔的，
    而站内其他分页器早就按 aria-label 的约定写好了；本类检查就是让这个约定不再
    靠人眼维持，新增分页器时漏了名字会直接红灯。

    另外要求当前页指示器带 aria-current="page"。只渲染「2 / 5」这段文本时，读屏
    软件知道有数字，不知道这就是当前所在页；aria-current 是唯一能把「当前位置」
    讲出来的属性。

    纯装饰的省略号（<span class="page-link" aria-hidden="true">…</span>）不进可访问
    名称计算，按 _is_hidden 跳过，不算缺陷。
    """

    HTML_COMMENT = re.compile(r'<!--.*?-->', re.S)

    def _sources(self):
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            text = self.HTML_COMMENT.sub(' ', template.read_text(encoding='utf-8'))
            yield relative, text

    def _page_links(self, text):
        """产出 (节点, 解析结果)；解析结果要留着，_accessible_name 要用它的 by_id。"""
        builder = _parse(text)
        for node in _iter_nodes(builder.root):
            if 'page-link' in (node.attrs.get('class') or '').split():
                yield node, builder

    def _in_active_item(self, node):
        parent = node.parent
        while parent is not None and parent.tag != '#root':
            classes = (parent.attrs.get('class') or '').split()
            if 'page-item' in classes:
                return 'active' in classes
            parent = parent.parent
        return False

    def test_every_page_link_has_an_accessible_name(self):
        offenders = []
        total = 0
        for relative, text in self._sources():
            for node, builder in self._page_links(text):
                if _is_hidden(node):
                    continue
                total += 1
                if not _accessible_name(node, builder.by_id):
                    offenders.append(
                        '%s: <%s class="page-link"> 没有可访问名称'
                        % (relative, node.tag))

        self.assertGreater(total, 0, '一个 page-link 都没扫到，检查逻辑失效了')
        self.assertEqual(
            offenders, [],
            '分页链接要读得出名字（WCAG 2.4.4 / 4.1.2）。纯图标链接补 '
            'aria-label，图标本身加 aria-hidden="true"：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

    def test_current_page_is_marked_as_current(self):
        offenders = []
        total = 0
        for relative, text in self._sources():
            for node, _builder in self._page_links(text):
                if not self._in_active_item(node):
                    continue
                total += 1
                if (node.attrs.get('aria-current') or '').strip() != 'page':
                    offenders.append(
                        '%s: 当前页指示器缺 aria-current="page"' % relative)

        self.assertGreater(total, 0, '一个当前页指示器都没扫到，检查逻辑失效了')
        self.assertEqual(
            offenders, [],
            '当前页要标明 aria-current="page"，读屏软件才念得出「当前页」'
            '而不是一串数字：\n'
            + '\n'.join('  ' + item for item in offenders),
        )

    def test_current_page_indicator_names_the_page_and_total(self):
        """当前页不能只靠「2 / 5」这段可见文本当名字。

        aria-current 只说明「这是当前位置」，不说明「这是第几页、一共几页」。
        同页出现多个分页器时问题才暴露：收件箱页同时有「收到的消息」和「发出的
        消息」两个分页器，两处裸「2 / 5」在辅助技术里念起来一模一样，用户根本
        分不清自己站在哪个列表的第几页。所以当前页要显式写 aria-label。

        光写了还不够——标签里必须带上可见文本用到的页码占位符。只写死
        aria-label="第 1 页" 这种复制来的常量，翻到第二页就名不副实，比不写更糟：
        读屏软件会笃定地念出一个错的页码。这里用占位符交叉验证把这种情况挡下来。

        纯装饰的省略号按 _is_hidden 跳过，不进本检查。
        """
        offenders = []
        total = 0
        for relative, text in self._sources():
            for node, _builder in self._page_links(text):
                if _is_hidden(node) or not self._in_active_item(node):
                    continue
                total += 1
                label = (node.attrs.get('aria-label') or '').strip()
                if not label:
                    offenders.append(
                        '%s: 当前页只靠可见文本当名字，同页多个分页器时分不清'
                        '是谁的当前页，补 aria-label' % relative)
                    continue
                placeholders = set(
                    re.findall(r'\{\{\s*([^}]+?)\s*\}\}', _text_of(node)))
                if placeholders and not any(p in label for p in placeholders):
                    offenders.append(
                        '%s: aria-label="%s" 没带上可见文本的页码占位符 %s，'
                        '复制来的常量翻页就名不副实'
                        % (relative, label, '、'.join(sorted(placeholders))))

        self.assertGreater(total, 0, '一个当前页指示器都没扫到，检查逻辑失效了')
        self.assertEqual(
            offenders, [],
            '当前页要显式写 aria-label，并带上页码占位符：\n'
            + '\n'.join('  ' + item for item in offenders),
        )


class GridFirstCellTests(SimpleTestCase):
    """窄首列网格的首格内容契约：固定宽度的第一轨只放得了很短的内容。

    这类缺陷长得很有规律，而且页面上一眼看不出病因：一条 grid 规则把第一轨写成
    42px / 72px / 89.6px 这样的固定长度，首格自然是图标、时间戳、序号这类一两个
    字的东西。可模板是会长大的——有人往同一行塞一个九字标签，轨道放不下就折行，
    行高从 20px 涨到 59px，整张卡片跟着错位；或者反过来，把只有三格内容的行套进
    四轨模板，最后一轨永远空着，数字和单位脱节。运营看板那张「仍未真正收到的卖家」
    两个毛病一起犯过，修完之后才决定把它钉成契约。

    浏览器审计当然抓得到，但代价是逐页逐宽度量，跑一轮以小时计，而且只有数据恰好
    渲染出那一行时才照得到。这里改成约束样式表和模板源，秒级跑完：

    1. 注册表守卫。把样式表里所有「首轨是固定长度且不超过 170px」的
       grid-template-columns 规则都列出来，要求每条都在契约表里登记过。新增一条
       窄首列规则而没人想过首格放什么，这一步就红。
    2. 内容契约。对登记过的选择器扫全部模板源，断言匹配元素的首个子元素落在允许
       集合里。允许条目同时约束行上的修饰类——.activity-row 的首格可以是 <span>，
       但只在带 .activity-row--wide-label（首轨改宽）的那行上成立。
    3. 伪元素契约。卖家工作台那张表窄屏时首格是
       ::before{content:attr(data-label)}，DOM 里根本没有子元素可查，只能反过来
       约束属性文本的长度。

    模板源要先内联 {% include %}：.seller-desk-table--stacked 挂在 _my_items_table.html
    的 <table> 上，.seller-desk-row td[data-label] 却在被 include 的 _my_item_row.html
    里。跨文件的选择器单文件扫，一条都匹配不到——契约会悄悄变成空转。

    还有一条教训写在最后一项检查里：运营看板和搜索洞察的分区默认是懒加载的，
    html.js 下 .ops-section[data-ops-deferred] > * { display: none }。整轮浏览器
    溢出扫描曾经一次都没量到过它们，34 + 13 个分区全是盲区。谁把标记去掉，
    谁就把下一个审审美的人送回盲区。
    """

    STYLESHEET = PROJECT_ROOT / 'static' / 'css' / 'style.css'
    MAIN_JS = PROJECT_ROOT / 'static' / 'js' / 'main.js'
    CSS_COMMENT = re.compile(r'/\*.*?\*/', re.S)
    GRID_COLUMNS = re.compile(r'grid-template-columns\s*:\s*([^;]+);')
    FIXED_TRACK = re.compile(r'^(\d*\.?\d+)(px|rem|em|pt)$')
    UNIT_TO_PX = {'px': 1.0, 'rem': 16.0, 'em': 16.0, 'pt': 96.0 / 72.0}
    MAX_FIRST_TRACK_PX = 170
    INCLUDE = re.compile(r"{%\s*include\s+['\"]([^'\"]+)['\"]")
    MAX_INCLUDE_DEPTH = 6
    SIMPLE_SELECTOR = re.compile(
        r'\.([\w-]+)'                       # .class
        r'|^([a-zA-Z][\w-]*)'               # 标签名，只在片段开头算
        r'|\[([\w-]+)(?:=(?:"([^"]*)"|\'([^\']*)\'|([^\]]*)))?\]'   # [attr] / [attr=val]
        r'|:not\(([^)]*)\)'                 # :not(简单选择器)
    )
    LAZY_HIDE_RULE = re.compile(
        r'html\.js\s+\.ops-section\[data-ops-deferred\]:not\(\.is-revealed\)\s*>\s*\*'
        r'[^{}]*\{\s*display:\s*none')

    # 首格是真实 DOM 子元素的选择器。
    # 每条 = ((首格标签, 首格必须带的 class), (行上必须同时出现的 class))
    GRID_FIRST_CELL_CONTRACTS = {
        '.auth-benefit-list li': (
            (('i', ()), ()),
        ),
        '.search-weekday-row': (
            (('span', ()), ()),
        ),
        '.ops-alert': (
            (('div', ('ops-alert-icon',)), ()),
        ),
        '.activity-row': (
            # 默认 42px 首轨只放得下 <time>；宽标签行必须自己把首轨改宽，
            # 否则「处于免打扰时段」这类长标签会折行把行高顶起来。
            (('time', ()), ()),
            (('span', ('text-muted',)), ('activity-row--wide-label',)),
        ),
        '.contribution-trend-chart .activity-row': (
            (('time', ()), ()),
        ),
        '.bulk-image-task': (
            (('span', ('bulk-image-task-index',)), ()),
        ),
        '.bulk-image-complete': (
            (('span', ('bulk-image-complete-icon',)), ()),
        ),
        '.chat-response-buckets li': (
            (('span', ('chat-response-bucket-label',)), ()),
        ),
        '.notification-response-buckets li': (
            (('span', ('notification-response-bucket-label',)), ()),
        ),
        '.supply-lifecycle-level': (
            (('span', ('supply-lifecycle-level-label',)), ()),
        ),
        '.trade-order-card': (
            (('a', ('trade-order-thumb',)), ()),
        ),
        '.meeting-event': (
            (('span', ('meeting-event-marker',)), ()),
        ),
        '.order-info-list': (
            (('dt', ()), ()),
        ),
    }

    # 首格是 ::before{content:attr(...)} 的选择器：DOM 里没有子元素可查，
    # 改成约束属性文本的字符数。值 = (属性名, 最多几个字)
    GRID_FIRST_CELL_PSEUDO_CONTRACTS = {
        '.seller-desk-table--stacked .seller-desk-row '
        'td[data-label]:not([data-label="商品"]):not(.seller-desk-check)':
            ('data-label', 4),
    }

    # (模板, 懒加载属性, 分区样式类, JS 里对应的选择器)
    LAZY_SECTIONS = (
        ('listings/operations_dashboard.html', 'data-ops-deferred', 'ops-section',
         '.ops-section[data-ops-deferred]'),
        ('listings/search_insights.html', 'data-si-deferred', 'si-section',
         '.si-section[data-si-deferred]'),
    )

    # ---------------------------------------------------------------- 样式表

    @classmethod
    def _rules(cls):
        """产出全部 (选择器, 声明体)，@media / @supports 里的规则一起收进来。

        注释先按等长空白替换掉：注释里的字符会打乱 { } 配平，偏移量跟着全漂。
        @keyframes / @font-face 整块跳过，里面的 0% / from 不是选择器。
        """
        css = cls.CSS_COMMENT.sub(
            lambda match: ''.join('\n' if ch == '\n' else ' ' for ch in match.group(0)),
            cls.STYLESHEET.read_text(encoding='utf-8'))

        def walk(text):
            found = []
            cursor = 0
            while True:
                brace = text.find('{', cursor)
                if brace < 0:
                    return found
                prelude = text[cursor:brace].strip()
                depth, index = 1, brace + 1
                while index < len(text) and depth:
                    if text[index] == '{':
                        depth += 1
                    elif text[index] == '}':
                        depth -= 1
                    index += 1
                body = text[brace + 1:index - 1]
                if prelude.startswith('@'):
                    if prelude.startswith('@media') or prelude.startswith('@supports'):
                        found.extend(walk(body))
                else:
                    found.append((prelude, body))
                cursor = index

        return walk(css)

    @classmethod
    def _narrow_first_tracks(cls):
        """产出 {归一化选择器: [首轨像素值, ...]}，只留固定长度的窄首轨。"""
        found = {}
        for selector, body in cls._rules():
            match = cls.GRID_COLUMNS.search(body)
            if not match:
                continue
            tracks = match.group(1).split()
            fixed = cls.FIXED_TRACK.match(tracks[0]) if tracks else None
            if not fixed:
                continue
            pixels = float(fixed.group(1)) * cls.UNIT_TO_PX[fixed.group(2)]
            if pixels > cls.MAX_FIRST_TRACK_PX:
                continue
            found.setdefault(' '.join(selector.split()), []).append(pixels)
        return found

    # ---------------------------------------------------------------- 模板源

    @classmethod
    def _template_sources(cls):
        """产出 (相对路径, 已内联 include 的模板源)。"""
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(TEMPLATES_DIR).as_posix()
            yield relative, cls._with_includes(
                template.read_text(encoding='utf-8'), frozenset(), 0)

    @classmethod
    def _with_includes(cls, text, seen, depth):
        if depth >= cls.MAX_INCLUDE_DEPTH:
            return text

        def inline(match):
            name = match.group(1)
            if name in seen:
                return ''
            target = TEMPLATES_DIR / name
            if not target.is_file():
                return ''
            return cls._with_includes(
                target.read_text(encoding='utf-8'), seen | {name}, depth + 1)

        return cls.INCLUDE.sub(inline, text)

    # ------------------------------------------------------------ 选择器匹配

    def _compound_matches(self, node, compound):
        tests = []
        for match in self.SIMPLE_SELECTOR.finditer(compound):
            name, tag, attr, double, single, bare, negated = match.groups()
            if name:
                tests.append(lambda n, v=name: v in (n.attrs.get('class') or '').split())
            elif tag:
                tests.append(lambda n, v=tag: n.tag == v)
            elif attr:
                expected = double if double is not None else (
                    single if single is not None else bare)
                if expected is None:
                    tests.append(lambda n, v=attr: v in n.attrs)
                else:
                    tests.append(
                        lambda n, v=attr, e=expected.strip():
                            (n.attrs.get(v) or '').strip() == e)
            elif negated:
                tests.append(lambda n, v=negated: not self._compound_matches(n, v))
        if not tests:
            return False
        return all(test(node) for test in tests)

    def _selector_matches(self, node, selector):
        compounds = selector.split()
        if not self._compound_matches(node, compounds[-1]):
            return False
        ancestor, index = node.parent, len(compounds) - 2
        while index >= 0:
            if ancestor is None or ancestor.tag == '#root':
                return False
            if self._compound_matches(ancestor, compounds[index]):
                index -= 1
            ancestor = ancestor.parent
        return True

    @staticmethod
    def _first_element(node):
        for child in node.children:
            if not isinstance(child, str):
                return child
        return None

    def _describe(self, node):
        first = self._first_element(node)
        if first is None:
            return '没有子元素'
        return '<%s class="%s">' % (first.tag, (first.attrs.get('class') or '').strip())

    # ------------------------------------------------------------------ 检查

    def test_every_narrow_first_track_rule_is_registered(self):
        registered = (set(self.GRID_FIRST_CELL_CONTRACTS)
                      | set(self.GRID_FIRST_CELL_PSEUDO_CONTRACTS))
        found = self._narrow_first_tracks()
        self.assertGreater(
            len(found), 0, '一条窄首列规则都没扫到，解析大概失效了')
        unregistered = sorted(
            '%s（首轨 %gpx）' % (selector, min(tracks))
            for selector, tracks in found.items() if selector not in registered)
        self.assertEqual(
            unregistered, [],
            '这些 grid 规则的第一轨是固定窄宽度，首格放什么必须先登记进契约表'
            '（GRID_FIRST_CELL_CONTRACTS / GRID_FIRST_CELL_PSEUDO_CONTRACTS）：\n'
            + '\n'.join('  ' + item for item in unregistered))

    def test_narrow_first_track_cells_only_hold_expected_content(self):
        problems = []
        matched = {}
        parsed = [(relative, _parse(text).root) for relative, text in self._template_sources()]
        for selector, allowed in self.GRID_FIRST_CELL_CONTRACTS.items():
            for relative, root in parsed:
                for node in _iter_nodes(root):
                    if not self._selector_matches(node, selector):
                        continue
                    matched[selector] = matched.get(selector, 0) + 1
                    if self._cell_allowed(node, allowed):
                        continue
                    problems.append('%s：%s 的首格是 %s' % (relative, selector, self._describe(node)))

        for selector in sorted(self.GRID_FIRST_CELL_CONTRACTS):
            self.assertIn(
                selector, matched,
                '契约表里的 %s 在模板里一次都没匹配到，检查已经空转了' % selector)
        self.assertEqual(
            problems, [],
            '窄首列里放了放不下的内容，要么换内容，要么给行加修饰类把首轨改宽：\n'
            + '\n'.join('  ' + item for item in sorted(problems)))

    def _cell_allowed(self, node, allowed):
        first = self._first_element(node)
        if first is None:
            return False
        row_classes = (node.attrs.get('class') or '').split()
        first_classes = (first.attrs.get('class') or '').split()
        for (tag, required), row_required in allowed:
            if first.tag != tag:
                continue
            if not set(required) <= set(first_classes):
                continue
            if not set(row_required) <= set(row_classes):
                continue
            return True
        return False

    def test_pseudo_element_first_cells_stay_short_enough(self):
        problems = []
        matched = set()
        for selector, (attribute, limit) in self.GRID_FIRST_CELL_PSEUDO_CONTRACTS.items():
            # ::before 那条规则的选择器是同一个前缀加 ::before，用前缀匹配一起收进来。
            bodies = [body for sel, body in self._rules()
                      if ' '.join(sel.split()).startswith(selector)]
            self.assertTrue(
                bodies, '契约表里的 %s 在样式表里已经不存在了' % selector)
            self.assertTrue(
                any('attr(%s)' % attribute in body for body in bodies),
                '%s 的首格不再是 ::before 伪元素，契约该换个登记方式了' % selector)
            for relative, text in self._template_sources():
                for node in _iter_nodes(_parse(text).root):
                    if not self._selector_matches(node, selector):
                        continue
                    matched.add(selector)
                    value = (node.attrs.get(attribute) or '').strip()
                    if len(value) > limit:
                        problems.append(
                            '%s：%s="%s" 有 %d 个字，%dpx 首轨放不下'
                            % (relative, attribute, value, len(value), limit))
        self.assertTrue(
            matched, '伪元素契约一条都没匹配到，检查已经空转了')
        self.assertEqual(
            problems, [],
            '窄屏时这些标签要挤进 ::before 伪元素，超长就会把内容顶出轨道：\n'
            + '\n'.join('  ' + item for item in sorted(problems)))

    def test_lazy_loaded_sections_stay_marked_for_forced_reveal(self):
        """懒加载分区必须留着标记，否则任何静态/渲染审计都会整片漏掉它们。

        运营看板 34 个分区、搜索洞察 13 个分区，在 html.js 下默认
        display:none，靠 IntersectionObserver 滚到才展开。浏览器审计不显式
        去掉 data-ops-deferred / data-si-deferred 再补 is-revealed，量到的
        就是一个空壳页面——上一轮整整两轮扫描都是这么白跑的。
        """
        problems = []
        css = self.STYLESHEET.read_text(encoding='utf-8')
        js = self.MAIN_JS.read_text(encoding='utf-8')
        for relative, attribute, section_class, selector in self.LAZY_SECTIONS:
            text = (TEMPLATES_DIR / relative).read_text(encoding='utf-8')
            deferred = len(re.findall(re.escape(attribute), text))
            sections = len(re.findall(r'\b%s\b' % re.escape(section_class), text))
            if deferred == 0:
                problems.append('%s：一个 %s 都没有' % (relative, attribute))
            if deferred > sections:
                problems.append(
                    '%s：%s 有 %d 个，比 %s 分区总数 %d 还多'
                    % (relative, attribute, deferred, section_class, sections))
            if selector not in js:
                problems.append('%s：JS 里找不到 %s' % (relative, selector))
        if not self.LAZY_HIDE_RULE.search(css):
            problems.append('样式表里没有 html.js 下懒加载分区的 display:none 规则')

        self.assertEqual(
            problems, [],
            '懒加载分区改坏了。这些分区无 JS 时不可见，任何溢出/视觉审计都必须'
            '先强制展开，标记一掉就会整片漏测：\n'
            + '\n'.join('  ' + item for item in problems))


class FilterPanelFlexTests(SimpleTestCase):
    """横向筛选行里的表单控件必须允许收缩，否则行会在中间视口溢出面板。

    通知中心的筛选行是四个控件一排：搜索框、两个下拉、一个提交按钮。搜索框写的是
    flex: 1 1 auto，两个下拉写的是 flex: 0 0 190px——刚性地钉在 190px。窄于 768px
    时有 flex-wrap: wrap 兜底，一行放不下就折行；可 768px 到 1023px 这一段既没折行、
    控件又都不肯让宽度，四个控件加三个间距需要 708px，而面板内容盒只有 672px，
    「应用筛选」按钮就整颗探到圆角边框外面 24px。页面上看不出病因：容器
    overflow-x 是 visible，页面本身不出现横向滚动条，只有按钮超出了自己的面板。

    私信页用的是同一个 .inbox-filter-panel，但只有一个下拉，放得下，所以同一个
    样式表在两个页面上一个出事一个不出事——这类缺陷只有把页面真的拉到那个宽度
    才照得到，而那一宽度落在常用笔记本和桌面之间，很容易整轮漏掉。

    这里改成约束样式表，秒级跑完：

    1. 收缩系数。筛选行里的表单控件不能是 flex: 0 0 <长度>，必须带 shrink，
       窄到放不下时自己让宽度，而不是把同一行的兄弟控件顶出容器。
    2. min-width: 0。<select> 的 min-content 宽度由最长的那条 option 决定，
       只给 flex-shrink 也会被 min-width:auto 挡死，必须显式置 0。
    3. 折行兜底。窄屏那条 flex-wrap: wrap 的媒体查询不能删，它是收缩也不够时的
       最后一道防线；断点也必须留在 768px 附近，不能被人随手抬上去。
    """

    STYLESHEET = PROJECT_ROOT / 'static' / 'css' / 'style.css'
    CSS_COMMENT = re.compile(r'/\*.*?\*/', re.S)
    FLEX_SHORTHAND = re.compile(r'flex\s*:\s*(-?[\d.]+)\s+(-?[\d.]+)\s+([^;]+);')
    FLEX_SHRINK_ONLY = re.compile(r'flex-shrink\s*:\s*(-?[\d.]+)')
    MIN_WIDTH_ZERO = re.compile(r'min-width\s*:\s*0(?:\s*;|\s*$)')
    MEDIA_QUERY = re.compile(
        r'@media\s+\(max-width:\s*([\d.]+)px\)\s*\{([\s\S]*?)\n\}')
    # 竖着叠放的兜底：控件占满一整行，flex 自然换行。
    STACK_BASIS = re.compile(r'flex-basis\s*:\s*100%')

    # 筛选行里的表单控件：必须允许收缩。
    SHRINKABLE_FILTER_CONTROLS = ('.inbox-status-field',)
    # 折行兜底所在的媒体查询上界。
    WRAP_BREAKPOINT_PX = 768
    WRAP_SELECTOR = '.inbox-filter-panel'

    @classmethod
    def _base_rules(cls, selector):
        """只取基础层（不在任何 @media 里）的规则。"""
        css = cls.CSS_COMMENT.sub(
            lambda match: ''.join('\n' if ch == '\n' else ' ' for ch in match.group(0)),
            cls.STYLESHEET.read_text(encoding='utf-8'))
        found, cursor = [], 0
        while True:
            brace = css.find('{', cursor)
            if brace < 0:
                return found
            prelude = css[cursor:brace].strip()
            depth, index = 1, brace + 1
            while index < len(css) and depth:
                if css[index] == '{':
                    depth += 1
                elif css[index] == '}':
                    depth -= 1
                index += 1
            if not prelude.startswith('@') and ' '.join(prelude.split()) == selector:
                found.append(css[brace + 1:index - 1])
            cursor = index

    def test_filter_controls_can_shrink(self):
        problems = []
        for selector in self.SHRINKABLE_FILTER_CONTROLS:
            bodies = self._base_rules(selector)
            self.assertTrue(
                bodies, '样式表里找不到 %s 的基础规则' % selector)
            for body in bodies:
                shorthand = self.FLEX_SHORTHAND.search(body)
                if shorthand:
                    shrink = float(shorthand.group(2))
                else:
                    only = self.FLEX_SHRINK_ONLY.search(body)
                    shrink = float(only.group(1)) if only else 1.0
                if shrink < 1:
                    problems.append(
                        '%s 的 flex 收缩系数是 %g：放不下时不肯让宽度，'
                        '会把同一行的兄弟控件顶出容器' % (selector, shrink))
                if not self.MIN_WIDTH_ZERO.search(body):
                    problems.append(
                        '%s 没有 min-width: 0：<select> 的 min-content 宽度由最长 '
                        'option 决定，flex-shrink 会被 min-width:auto 挡死' % selector)
        self.assertEqual(
            problems, [],
            '筛选行的表单控件改坏了。中间视口（768–1023px）既没折行兜底、'
            '控件又都不肯收缩，整行会溢出面板边框：\n'
            + '\n'.join('  ' + item for item in problems))

    def test_filter_panel_keeps_a_wrapping_fallback(self):
        """窄屏必须还能整行折起来，收缩到底也放不下时靠它兜底。"""
        problems = []
        saw_panel = False
        for match in self.MEDIA_QUERY.finditer(
                self.STYLESHEET.read_text(encoding='utf-8')):
            limit, body = float(match.group(1)), match.group(2)
            if self.WRAP_SELECTOR not in body:
                continue
            saw_panel = True
            # 断行有两条正当路子：整行开 flex-wrap，或者把每个控件按 100%
            #  basis 竖着叠起来。两条都没有，就等于这一档屏幕没有任何兜底。
            if 'flex-wrap: wrap' not in body and not self.STACK_BASIS.search(body):
                problems.append('%gpx 的断点里筛选行既不折行也不叠放' % limit)
            if limit > self.WRAP_BREAKPOINT_PX:
                problems.append(
                    '折行断点被抬到 %gpx：768–1023px 这段会连折行兜底一起失去'
                    % limit)
        self.assertTrue(
            saw_panel,
            '一条 @media 都没碰到 %s，这项检查空转了' % self.WRAP_SELECTOR)
        self.assertEqual(
            problems, [],
            '筛选行的折行兜底被改坏了：\n'
            + '\n'.join('  ' + item for item in problems))


class UnreadBadgeLiveRegionGuardTests(SimpleTestCase):
    """未读徽标挂了 aria-live，轮询不能反复重写没变化的数字。

    未读数每 30 秒轮询一次，但绝大多数轮询之间数字并没有变。如果
    updateUnreadBadge 无条件重写 textContent，读屏软件会周期性地把同一个
    「3」再播一遍，把用户正在读的内容打断。这里静态锁定写入前必须先比对
    已应用值：徽标和折叠态标签都只在值变化时才动 DOM。
    """

    SCRIPT = PROJECT_ROOT / 'static' / 'js' / 'main.js'
    BADGE_GUARD = 'badge.dataset.appliedCount'
    LABEL_GUARD = 'label.dataset.appliedLabel'

    def _script_text(self):
        return self.SCRIPT.read_text(encoding='utf-8')

    def test_badge_write_is_guarded_by_applied_value(self):
        text = self._script_text()
        self.assertIn(
            self.BADGE_GUARD, text,
            '未读徽标重写前没有比对已应用值，aria-live 会被轮询反复打断')
        self.assertIn(self.LABEL_GUARD, text,
                      '折叠态未读标签重写前没有比对已应用值，轮询会持续触碰 DOM')

    def test_guard_runs_before_writing_badge_text(self):
        text = self._script_text()
        badge_guard = text.find(self.BADGE_GUARD)
        label_guard = text.find(self.LABEL_GUARD)
        self.assertGreaterEqual(badge_guard, 0)
        self.assertGreaterEqual(label_guard, 0)
        badge_write = text.find('badge.textContent =', badge_guard)
        label_write = text.find('label.textContent =', label_guard)
        self.assertLess(
            badge_guard, badge_write,
            '徽标的值比对必须发生在 textContent 写入之前')
        self.assertLess(
            label_guard, label_write,
            '标签的值比对必须发生在 textContent 写入之前')


class UnreadToastFocusSafetyTests(SimpleTestCase):
    """自动消失的 toast 不能抽走键盘焦点。

    未读提醒包含链接和关闭按钮，9 秒后自动移除。如果移除瞬间键盘焦点
    还在 toast 里，焦点会掉回 body，Tab 序列从页面顶部重新开始。这里
    静态锁定三条防线：焦点进入时暂停计时、焦点真正移出才恢复计时、
    移除前把还在 toast 内的焦点送回导航上的未读入口。
    """

    SCRIPT = PROJECT_ROOT / 'static' / 'js' / 'main.js'

    def _script_text(self):
        return self.SCRIPT.read_text(encoding='utf-8')

    def test_toast_pauses_autodismiss_while_focus_is_inside(self):
        text = self._script_text()
        self.assertIn("toast.addEventListener('focusin'", text,
                      'toast 没有监听 focusin，焦点在里面时计时照走')
        self.assertIn("toast.addEventListener('focusout'", text,
                      'toast 没有监听 focusout，计时无法恢复')

    def test_focusout_inside_toast_does_not_restart_timer(self):
        text = self._script_text()
        self.assertIn(
            'if (toast.contains(event.relatedTarget)) return;', text,
            '焦点在 toast 内部移动会被 focusout 误判为移出并重置计时')

    def test_focus_is_returned_to_nav_anchor_before_removal(self):
        text = self._script_text()
        guard = text.find('if (toast.contains(document.activeElement)) unreadAnchor.focus();')
        removal = text.find('toast.remove();', guard)
        self.assertGreaterEqual(guard, 0,
                                '移除 toast 前没有把 toast 内的键盘焦点送回未读入口')
        self.assertGreater(removal, guard,
                           '焦点兜底必须发生在 toast.remove() 之前')


class UnreadToastRegionAnnouncementTests(SimpleTestCase):
    """多条 toast 共用一个 live region 时，只播报新增的那一条。

    toast 区域允许同时堆叠多条提醒（grid 布局 + prepend 新 toast）。
    aria-atomic="true" 会把整块区域当原子读出：每来一条新提醒，读屏
    软件把之前所有没关掉的旧 toast 连同新的一起重播一遍。这里锁定
    aria-atomic="false"，配合「新增节点」的 DOM 变化只播新内容。
    """

    TEMPLATE = PROJECT_ROOT / 'templates' / 'base.html'

    def _region_markup(self):
        text = self.TEMPLATE.read_text(encoding='utf-8')
        match = re.search(r'<div class="unread-toast-region"[^>]*>', text)
        self.assertIsNotNone(match, '找不到未读 toast 区域元素')
        return match.group(0)

    def test_region_is_a_polite_live_region(self):
        markup = self._region_markup()
        self.assertIn('aria-live="polite"', markup,
                      '未读提醒区域失去了 live region 语义')

    def test_region_is_not_atomic(self):
        markup = self._region_markup()
        self.assertIn('aria-atomic="false"', markup,
                      'aria-atomic="true" 会让每条新提醒连旧 toast 一起重播')

    def test_toasts_are_prepended_as_new_nodes(self):
        text = (PROJECT_ROOT / 'static' / 'js' / 'main.js').read_text(encoding='utf-8')
        self.assertIn('toastRegion.prepend(toast);', text,
                      'toast 不再作为新增节点进入区域时，需要重新评估播报策略')


class StylesheetBraceBalanceTests(SimpleTestCase):
    """样式表括号必须配平：少一个闭合括号，后面的规则整段失效。

    这是发生过一次的真实事故：style.css 在某处少写一个闭合括号后，
    浏览器从那个位置起把后续全部规则按无效语法丢弃，新页面样式看似
    「没生效」，且没有任何构建报错。CSS 解析是静默容错的，只有静态
    扫描能在提交前拦住这类回归。注释和字符串里的括号先剥掉，避免
    把 content: "{" 这类合法内容误判成语法错误。
    """

    COMMENT = re.compile(r'/\*.*?\*/', re.S)
    STRING = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')

    @classmethod
    def _code_without_comments_and_strings(cls, css_path):
        text = css_path.read_text(encoding='utf-8')
        text = cls.COMMENT.sub('', text)
        return cls.STRING.sub('', text)

    def test_stylesheet_braces_are_balanced(self):
        problems = []
        seen_any = False
        for css_path in sorted((PROJECT_ROOT / 'static' / 'css').glob('*.css')):
            seen_any = True
            relative = css_path.relative_to(PROJECT_ROOT).as_posix()
            code = self._code_without_comments_and_strings(css_path)
            depth = 0
            unclosed_lines = None
            for line_number, line in enumerate(
                    code.splitlines(), start=1):
                for character in line:
                    if character == '{':
                        depth += 1
                    elif character == '}':
                        depth -= 1
                        if depth < 0:
                            problems.append(
                                '%s:%d 出现多余的 }' % (relative, line_number))
                            depth = 0
            if depth > 0:
                unclosed_lines = depth
                problems.append(
                    '%s 还有 %d 个 { 没有闭合：浏览器会从第一个未闭合规则起'
                    '丢弃后续全部样式' % (relative, unclosed_lines))
        self.assertTrue(seen_any, '没有扫到任何样式表，检查逻辑失效了')
        self.assertEqual(
            problems, [],
            '样式表括号配平被破坏：\n' + '\n'.join('  ' + item for item in problems))


class TemplateBlockTagBalanceTests(SimpleTestCase):
    """模板块级标签必须配平：错配只在特定分支数据下才炸。

    Django 的模板解析是懒加载的：{% if %}/{% endif %} 错配的模板只有
    被渲染时才抛 TemplateSyntaxError，而全量测试只点亮当前数据恰好
    走到的分支——错误页、邮件模板、他人视角的区块都可能漏测。这里
    静态扫描全部模板源，检查成对块级标签的开闭与嵌套顺序，把这类
    回归拦在提交前。注意 {% verbatim %} 内部出现 {% %} 形似标签时
    会误报，当前项目未使用该标签；若将来引入需先把扫描升级为
    verbatim 感知。
    """

    TAG = re.compile(r'{%\s*(\w+)(.*?)%\s*}', re.S)
    PAIRS = {
        'if': 'endif', 'ifchanged': 'endifchanged', 'for': 'endfor',
        'block': 'endblock', 'spaceless': 'endspaceless',
        'autoescape': 'endautoescape', 'comment': 'endcomment',
        'verbatim': 'endverbatim', 'with': 'endwith', 'filter': 'endfilter',
        'localize': 'endlocalize', 'timezone': 'endtimezone',
        'language': 'endlanguage',
    }

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.start_tags = {name: name for name in cls.PAIRS}
        cls.end_tags = {end: start for start, end in cls.PAIRS.items()}

    def test_block_tags_are_balanced(self):
        problems = []
        total_blocks = 0
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(PROJECT_ROOT).as_posix()
            text = template.read_text(encoding='utf-8')
            stack = []
            for match in self.TAG.finditer(text):
                name = match.group(1)
                line = text.count('\n', 0, match.start()) + 1
                if name in self.start_tags:
                    stack.append((name, line))
                    total_blocks += 1
                elif name in self.end_tags:
                    opener = self.end_tags[name]
                    if not stack or stack[-1][0] != opener:
                        problems.append(
                            '%s:%d 的 %s 没有匹配的 %s' % (
                                relative, line, name, opener))
                        # 尽力恢复栈状态，继续找同一文件里后续的问题。
                        for index in range(len(stack) - 1, -1, -1):
                            if stack[index][0] == opener:
                                del stack[index:]
                                break
                    else:
                        stack.pop()
            for name, line in stack:
                problems.append('%s:%d 的 %s 没有闭合' % (relative, line, name))
        self.assertGreater(total_blocks, 0, '没有扫到任何块级标签，检查逻辑失效了')
        self.assertEqual(
            problems, [],
            '模板块级标签配平被破坏：\n' + '\n'.join('  ' + item for item in problems))


class HtmlStructuralTagBalanceTests(SimpleTestCase):
    """结构容器标签必须配平：浏览器会静默修，错误没人看见。

    HTML 解析是静默容错的：少一个 </div> 或多一个 </section>，浏览器
    自动补/忽略，页面看起来一切正常，真实 DOM 却和作者意图不一致，
    后续往模板里加内容时会把新节点挂到错误的层级上。真实发生过：
    notifications.html 每个日期分组少一个 </div>、结尾多一个
    </section>，都是靠这类扫描找出来的。可选闭合标签（p、li、tr、td
    等）按 HTML 规则允许省略，不纳入检查；这里只锁结构容器标签。
    """

    STRUCTURAL = (
        'div', 'section', 'article', 'header', 'footer', 'nav', 'main',
        'aside', 'form', 'table', 'thead', 'tbody', 'tfoot', 'ul', 'ol',
        'dl', 'figure', 'blockquote', 'button', 'a', 'select', 'textarea',
        'template', 'details', 'dialog', 'picture', 'svg', 'script',
        'style', 'iframe', 'video', 'audio',
    )
    HTML_COMMENT = re.compile(r'<!--.*?-->', re.S)
    DJANGO_COMMENT = re.compile(r'\{#.*?#\}', re.S)

    def test_structural_tags_are_balanced(self):
        open_pattern = re.compile(
            r'<(' + '|'.join(self.STRUCTURAL) + r')\b[^>]*?(/?)>', re.I)
        close_pattern = re.compile(
            r'</(' + '|'.join(self.STRUCTURAL) + r')\s*>', re.I)
        problems = []
        total_opens = 0
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(PROJECT_ROOT).as_posix()
            text = template.read_text(encoding='utf-8')
            text = self.HTML_COMMENT.sub('', text)
            text = self.DJANGO_COMMENT.sub('', text)
            events = []
            for match in open_pattern.finditer(text):
                if match.group(2):
                    continue
                line = text.count('\n', 0, match.start()) + 1
                events.append((match.start(), 'open', match.group(1).lower(), line))
            for match in close_pattern.finditer(text):
                line = text.count('\n', 0, match.start()) + 1
                events.append((match.start(), 'close', match.group(1).lower(), line))
            events.sort()
            stack = []
            for _, kind, name, line in events:
                if kind == 'open':
                    stack.append((name, line))
                    total_opens += 1
                else:
                    if not stack or stack[-1][0] != name:
                        expected = stack[-1][0] if stack else '空栈'
                        problems.append(
                            '%s:%d 的 </%s> 没有匹配的 <%s>（栈顶是 %s）' % (
                                relative, line, name, name, expected))
                        for index in range(len(stack) - 1, -1, -1):
                            if stack[index][0] == name:
                                del stack[index:]
                                break
                    else:
                        stack.pop()
            for name, line in stack:
                problems.append('%s:%d 的 <%s> 没有闭合' % (relative, line, name))
        self.assertGreater(
            total_opens, 0, '没有扫到任何结构标签，检查逻辑失效了')
        self.assertEqual(
            problems, [],
            '结构容器标签配平被破坏：\n' + '\n'.join('  ' + item for item in problems))




class ProductMediaPlaceholderLayoutTests(SimpleTestCase):
    """商品占位图必须保留宽高；列表里的商品图必须懒加载。

    no-image.png 是所有“没有商品图”分支共用的哨兵图。它本身有 260×260
    的固定尺寸，但只要模板忘记写 width/height，浏览器在图片加载前就没有
    任何布局信号；列表越长、网络越慢，页面跳动越明显。列表/订单这类天然
    在首屏下方的商品图也不应抢首屏带宽，漏掉 loading="lazy" 时占位图反而
    会和真实图一起立刻请求。这里静态扫描模板源，把这些低成本回归拦在
    提交前；商品详情主图是首屏图，保持 eager，不纳入懒加载要求。
    """

    LIST_CONTEXTS = (
        TEMPLATES_DIR / 'listings' / '_item_card.html',
        TEMPLATES_DIR / 'listings' / 'my_orders.html',
        TEMPLATES_DIR / 'listings' / '_my_item_row.html',
    )

    def test_placeholders_declare_dimensions(self):
        problems = []
        total_placeholders = 0
        for template in sorted(TEMPLATES_DIR.rglob('*.html')):
            relative = template.relative_to(PROJECT_ROOT).as_posix()
            root = _parse(template.read_text(encoding='utf-8')).root
            for image in _iter_nodes(root, {'img'}):
                src = image.attrs.get('src') or ''
                if 'img/no-image.png' not in src:
                    continue
                total_placeholders += 1
                missing = [name for name in ('width', 'height') if not image.attrs.get(name)]
                if missing:
                    problems.append(
                        '%s 的 no-image 占位图缺少 %s' % (relative, '、'.join(missing)))
        self.assertGreater(total_placeholders, 0, '没有扫到商品占位图，检查逻辑失效了')
        self.assertEqual(
            problems, [],
            '商品占位图缺少宽高，页面在图片加载前会跳动：\n' + '\n'.join('  ' + item for item in problems))

    def test_list_media_is_lazy_loaded(self):
        problems = []
        total_images = 0
        for template in self.LIST_CONTEXTS:
            relative = template.relative_to(PROJECT_ROOT).as_posix()
            root = _parse(template.read_text(encoding='utf-8')).root
            for image in _iter_nodes(root, {'img'}):
                total_images += 1
                if image.attrs.get('loading') != 'lazy':
                    problems.append('%s 的商品图缺少 loading="lazy"' % relative)
        self.assertGreater(total_images, 0, '没有扫到列表商品图，检查逻辑失效了')
        self.assertEqual(
            problems, [],
            '首屏下方商品图必须懒加载：\n' + '\n'.join('  ' + item for item in problems))

    def test_related_detail_media_is_lazy_loaded(self):
        template = TEMPLATES_DIR / 'listings' / 'item_detail.html'
        root = _parse(template.read_text(encoding='utf-8')).root

        def is_related(image):
            current = image.parent
            while current:
                classes = current.attrs.get('class') or ''
                if 'related-item' in classes.split():
                    return True
                current = current.parent
            return False

        related = [image for image in _iter_nodes(root, {'img'}) if is_related(image)]
        problems = ['同类好物列表中的商品图缺少 loading="lazy"'] if not related or any(
            image.attrs.get('loading') != 'lazy' for image in related) else []
        self.assertEqual(problems, [])
