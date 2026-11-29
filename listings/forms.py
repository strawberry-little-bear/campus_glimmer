from datetime import time, timedelta
from decimal import Decimal

from django import forms
from django.core.files.uploadedfile import UploadedFile
from django.db.models import Q
from django.utils import timezone

from .campus_location_service_hours import evaluate_location_service_window
from .image_processing import ItemImageLimitError, normalize_item_image
from .models import CampusCampaign, CampusLocation, Category, DemandPost, Item, ItemImage, LostFoundImage, LostFoundLead, LostFoundPost, LostFoundReport, MeetingAppointment, MeetingIncident, MeetingResponseReminderReview, MutualAidFeedback, NotificationPreference, DemandResponse, Order, OrderDispute, OrderDisputeEvidence, Rating, Report, SavedSearch


class StyledModelFormMixin:
    # RadioSelect / CheckboxSelectMultiple 的 class 会同时落到外层容器和每一个选项上
    # （见下面 ChoiceGroupMixin 的说明），套上 form-control 等于把每个选项画成输入框。
    # 这类控件由 ChoiceGroupMixin 自己管样式，_style_fields 不要插手。
    _container_choice_widgets = (forms.RadioSelect, forms.CheckboxSelectMultiple)

    def _style_fields(self):
        for field in self.fields.values():
            if isinstance(field.widget, self._container_choice_widgets):
                continue
            # Select 的默认类是 form-select，不是 form-control：Bootstrap 5 把下拉
            # 箭头画在 form-select 上，挂成 form-control 就是一个没有箭头的下拉框，
            # 用户看不出来这里可以点开。SavedSearchForm.notify_frequency 就是这么
            # 漏的——字段在表单体里声明，没走 Meta.widgets，也就没人记得补类名。
            default = 'form-select' if isinstance(field.widget, forms.Select) else 'form-control'
            field.widget.attrs.setdefault('class', default)

    def __init__(self, *args, **kwargs):
        # 样式统一由 mixin 自己负责：以前每个子类都要在 __init__ 里手抄一句
        # self._style_fields()，漏抄的那个（DemandResponseForm）就让整个表单
        # 退回 Bootstrap 默认外观，而页面不报错，只有截图才看得出来。
        super().__init__(*args, **kwargs)
        self._style_fields()


class ChoiceGroupMixin:
    """把选项组的类名只挂到外层容器上，不污染单个选项。

    RadioSelect / CheckboxSelectMultiple 继承 ChoiceWidget，
    option_inherits_attrs 为 True 时 create_option 会把 self.attrs 合并进每个选项，
    于是 attrs 里的 class 会同时出现在外层容器和每个 input 上。后果不是「多写了一个
    类名」：Bootstrap 的 .form-check-input 有 width: 1em，套到容器上会把整个选项组压成
    一颗 14px 的圆点，选项文字被挤出可视区；.form-control 套上去则会把每个选项变成
    一个完整输入框。踩过两次，都是页面不报错、只有截图才看得出来的那种。

    这里改为在渲染上下文里单独给容器注入类名，选项本身的样式交给 CSS 后代选择器。
    """

    container_class = ''

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        if self.container_class:
            context['widget']['attrs']['class'] = self.container_class
        return context


class RadioCardGroup(ChoiceGroupMixin, forms.RadioSelect):
    """单选卡片组：失物招领的记录类型、互助结果这类二选一场合。"""

    container_class = 'choice-card-group'


class CheckboxCardGroup(ChoiceGroupMixin, forms.CheckboxSelectMultiple):
    """多选卡片组：互助反馈的标签。"""

    container_class = 'choice-card-group'


class FavoriteCollectionForm(forms.Form):
    name = forms.CharField(
        label='分组名称', max_length=40,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': '例如：教材、宿舍、想买',
        }),
    )

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if not name:
            raise forms.ValidationError('请填写分组名称。')
        return name


class NotificationPreferenceForm(forms.ModelForm):
    class Meta:
        model = NotificationPreference
        fields = [
            'order_created', 'gift_application', 'gift_application_status', 'order_status',
            'rating_received', 'message_received', 'comment_received', 'saved_search_match',
            'item_available', 'item_price_drop', 'item_expired', 'order_dispute', 'meeting_incident',
            'order_expiring', 'order_expired', 'meeting_response_pending',
            'report_update', 'moderation_update',
            'operations_digest', 'demand_match', 'demand_response',
            'lost_found_match', 'lost_found_lead', 'opportunity_digest', 'mutual_aid_feedback',
            'saved_search_digest', 'campaign_update', 'lifecycle_reminder',
            'quiet_hours_enabled', 'quiet_hours_start', 'quiet_hours_end',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field_name, field in self.fields.items():
            if field_name == 'quiet_hours_enabled':
                field.widget = forms.CheckboxInput(
                    attrs={'class': 'form-check-input', 'aria-labelledby': 'quiet-hours-title'},
                )
            elif field_name in {'quiet_hours_start', 'quiet_hours_end'}:
                field.required = False
                field.widget = forms.TimeInput(
                    format='%H:%M', attrs={'type': 'time', 'class': 'form-control'},
                )
            else:
                field.widget = forms.CheckboxInput(attrs={'class': 'form-check-input'})

    def clean(self):
        cleaned_data = super().clean()
        defaults = {'quiet_hours_start': time(22, 0), 'quiet_hours_end': time(8, 0)}
        for field_name, default in defaults.items():
            if not cleaned_data.get(field_name):
                cleaned_data[field_name] = getattr(self.instance, field_name, None) or default
        if (
            cleaned_data.get('quiet_hours_enabled')
            and cleaned_data.get('quiet_hours_start')
            and cleaned_data.get('quiet_hours_end')
            and cleaned_data['quiet_hours_start'] == cleaned_data['quiet_hours_end']
        ):
            raise forms.ValidationError('免打扰开始时间和结束时间不能相同，请至少保留一个小时的可用时段。')
        return cleaned_data


class CampaignUpdateSubscriptionForm(forms.Form):
    notify_updates = forms.BooleanField(
        label='订阅专题上新摘要', required=False,
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )
    update_frequency = forms.ChoiceField(
        label='摘要频率',
        choices=(('daily', '每日摘要'), ('weekly', '每周摘要')),
        widget=forms.Select(attrs={'class': 'form-select'}),
    )


class DemandResponseForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = DemandResponse
        fields = ['message']
        widgets = {
            'message': forms.Textarea(attrs={
                'rows': 3,
                'placeholder': '说明商品成色、可交付时间或你希望补充的信息（可选）。',
            }),
        }


class MutualAidFeedbackForm(StyledModelFormMixin, forms.Form):
    outcome = forms.ChoiceField(
        label='互助结果',
        choices=MutualAidFeedback.OUTCOME_CHOICES,
        widget=RadioCardGroup(),
        help_text='结果只记录互助是否形成闭环，不会替代交易评价。',
    )
    tags = forms.MultipleChoiceField(
        label='可以勾选的反馈标签',
        choices=MutualAidFeedback.TAG_CHOICES,
        required=False,
        widget=CheckboxCardGroup(),
        help_text='选择最符合这次互助过程的标签。',
    )
    note = forms.CharField(
        label='补充说明',
        required=False,
        max_length=500,
        widget=forms.Textarea(attrs={
            'rows': 3,
            'placeholder': '补充一句可帮助后续跟进的说明（可选）。',
        }),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def clean_tags(self):
        return list(self.cleaned_data.get('tags') or [])


class ItemForm(StyledModelFormMixin, forms.ModelForm):
    expires_at = forms.DateTimeField(
        label='展示截止时间',
        required=False,
        input_formats=['%Y-%m-%dT%H:%M'],
        widget=forms.DateTimeInput(
            format='%Y-%m-%dT%H:%M',
            attrs={'type': 'datetime-local'},
        ),
        help_text='可选。到期后自动下架；不填写表示长期展示。',
    )

    class Meta:
        model = Item
        fields = ['title', 'description', 'trade_mode', 'price', 'deposit_amount', 'borrow_days', 'category', 'location', 'campaign', 'condition', 'expires_at']
        widgets = {
            'description': forms.Textarea(attrs={'rows': 6, 'placeholder': '介绍商品的新旧程度、配件、交易方式等'}),
            'price': forms.NumberInput(attrs={'min': '0', 'step': '0.01', 'placeholder': '0.00'}),
            'deposit_amount': forms.NumberInput(attrs={'min': '0', 'step': '0.01', 'placeholder': '0.00'}),
            'borrow_days': forms.NumberInput(attrs={'min': '1', 'max': '90', 'placeholder': '7'}),
            'condition': forms.TextInput(attrs={'placeholder': '例如：全新、9成新、轻微使用痕迹'}),
            'location': forms.Select(attrs={'class': 'form-select'}),
        }
        help_texts = {
            'location': '填写方便见面的地点，让交易更清晰。',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 批量发布的“共同设置”和“商品行”会继承这份表单，但各字段子集不同；
        # 初始化时按实际存在的字段处理，避免子类碰到 KeyError。
        for field_name in ('trade_mode', 'category', 'location', 'campaign'):
            if field_name in self.fields:
                self.fields[field_name].widget.attrs['class'] = 'form-select'
        # 押金和借用天数只有“限期借用”需要；出售和赠送可以留空。
        for field_name in ('deposit_amount', 'borrow_days'):
            if field_name in self.fields:
                self.fields[field_name].required = False
                self.fields[field_name].widget.attrs['class'] = 'form-control'
        # Keep existing integrations and older saved forms compatible: sale is the
        # historical default when the new field is omitted from a POST.
        if 'trade_mode' in self.fields:
            self.fields['trade_mode'].required = False
            self.fields['trade_mode'].initial = self.instance.trade_mode or 'sale'
        if 'location' in self.fields:
            self.fields['location'].queryset = CampusLocation.objects.filter(is_active=True)
            self.fields['location'].empty_label = '请选择交易地点（可选）'
            self.fields['location'].help_text = '填写方便见面的地点，让交易更清晰。'
        if 'campaign' in self.fields:
            campaign_filter = Q(is_active=True)
            if self.instance and self.instance.campaign_id:
                campaign_filter |= Q(pk=self.instance.campaign_id)
            self.fields['campaign'].queryset = CampusCampaign.objects.filter(
                campaign_filter,
            ).order_by('-starts_at', 'title')
            self.fields['campaign'].empty_label = '不加入专题（可选）'
            self.fields['campaign'].help_text = '可加入毕业季、教材交换周等正在运营的校园专题。'
        if 'expires_at' in self.fields:
            self.fields['expires_at'].widget.attrs['class'] = 'form-control'

    def clean(self):
        cleaned_data = super().clean()
        mode = cleaned_data.get('trade_mode') or 'sale'
        cleaned_data['trade_mode'] = mode
        if mode in {'free', 'borrow'}:
            cleaned_data['price'] = Decimal('0.00')
        if mode == 'borrow':
            borrow_days = cleaned_data.get('borrow_days') or 7
            deposit_amount = cleaned_data.get('deposit_amount') or Decimal('0.00')
            if not 1 <= borrow_days <= 90:
                self.add_error('borrow_days', '借用期限必须在 1 到 90 天之间。')
            if deposit_amount < 0:
                self.add_error('deposit_amount', '借用押金不能为负数。')
            cleaned_data['borrow_days'] = borrow_days
            cleaned_data['deposit_amount'] = deposit_amount
        else:
            cleaned_data['borrow_days'] = cleaned_data.get('borrow_days') or 7
            cleaned_data['deposit_amount'] = Decimal('0.00')
        return cleaned_data

    def clean_expires_at(self):
        value = self.cleaned_data.get('expires_at')
        if value and timezone.is_naive(value):
            value = timezone.make_aware(value, timezone.get_current_timezone())
        if value and value <= timezone.now():
            raise forms.ValidationError('展示截止时间必须晚于当前时间。')
        return value


class BulkListingRenewalForm(forms.Form):
    """批量设置本批次商品新的展示截止时间。"""

    expires_at = forms.DateTimeField(
        label='新的展示截止时间',
        required=True,
        input_formats=['%Y-%m-%dT%H:%M'],
        widget=forms.DateTimeInput(
            format='%Y-%m-%dT%H:%M',
            attrs={'type': 'datetime-local', 'class': 'form-control'},
        ),
        help_text='必须晚于当前时间，且不能超过 90 天。',
    )

    def clean_expires_at(self):
        value = self.cleaned_data['expires_at']
        if timezone.is_naive(value):
            value = timezone.make_aware(value, timezone.get_current_timezone())
        now = timezone.now()
        if value <= now:
            raise forms.ValidationError('新的展示截止时间必须晚于当前时间。')
        if value > now + timezone.timedelta(days=90):
            raise forms.ValidationError('新的展示截止时间不能超过 90 天。')
        return value


class BulkListingSettingsForm(ItemForm):
    """毕业季批量发布本批次共用的设置。"""

    class Meta(ItemForm.Meta):
        fields = ['category', 'location', 'campaign', 'expires_at']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['category'].label = '本批次分类'
        self.fields['location'].label = '本批次交易地点'
        self.fields['campaign'].label = '加入校园专题'


class BulkListingRowForm(ItemForm):
    """批量发布中的单件商品行；分类、地点和专题由本批次共同设置提供。"""

    class Meta(ItemForm.Meta):
        fields = [
            'title', 'description', 'trade_mode', 'price', 'deposit_amount',
            'borrow_days', 'condition',
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 浏览器会提交空行里的空输入。若这里保持模型必填，空行会先在字段
        # 校验阶段失败，无法进入“完全空行忽略”的批次规则。
        for field_name in ('title', 'description', 'price', 'condition'):
            self.fields[field_name].required = False
        self.fields['price'].label = '价格（元）'
        self.fields['borrow_days'].widget.attrs['min'] = '1'

    def clean(self):
        # ItemForm 会把空押金、空借用天数整理成默认值；判断“是否空行”
        # 必须先看用户原始输入，不能看整理后的 cleaned_data。
        raw_row_fields = (
            'title', 'description', 'price', 'deposit_amount',
            'borrow_days', 'condition',
        )
        has_row_data = any(
            str(self.data.get(self.add_prefix(field_name)) or '').strip()
            for field_name in raw_row_fields
        )
        if (self.data.get(self.add_prefix('trade_mode')) or 'sale') != 'sale':
            has_row_data = True

        cleaned_data = super().clean()
        title = (cleaned_data.get('title') or '').strip()
        if not title and has_row_data:
            self.add_error('title', '请填写商品标题，或清空整行。')
        if title:
            if not cleaned_data.get('description'):
                self.add_error('description', '填写商品后需要补充描述。')
            if not cleaned_data.get('condition'):
                self.add_error('condition', '填写商品后需要说明成色。')
            if (cleaned_data.get('trade_mode') or 'sale') == 'sale' and cleaned_data.get('price') is None:
                self.add_error('price', '出售商品需要填写价格。')
        return cleaned_data


class BulkListingFormSet(forms.BaseFormSet):
    """守住批量发布的服务端边界：至少一件、同批标题不重复。"""

    def clean(self):
        super().clean()
        if any(self.errors):
            return

        seen_titles = {}
        filled_count = 0
        for form in self.forms:
            if self._should_delete_form(form):
                continue
            title = (form.cleaned_data.get('title') or '').strip()
            if not title:
                continue
            filled_count += 1
            key = title.casefold()
            if key in seen_titles:
                form.add_error('title', '同一批次内不能重复填写这个标题。')
                seen_titles[key].add_error('title', '同一批次内不能重复填写这个标题。')
            else:
                seen_titles[key] = form

        if not filled_count:
            raise forms.ValidationError('请至少填写一件商品。')


BulkListingRowFormSet = forms.formset_factory(
    BulkListingRowForm,
    formset=BulkListingFormSet,
    extra=5,
    max_num=20,
    validate_max=True,
    can_delete=True,
)


class ItemImageForm(StyledModelFormMixin, forms.ModelForm):
    image = forms.ImageField(
        label='图片', required=False,
        # 删除已有图片走表单的 DELETE 控件；这里不需要 widget 自带的
        # “Clear”复选框，避免它和产品删除入口语义冲突。
        widget=forms.FileInput(attrs={'accept': 'image/*'}),
    )

    class Meta:
        model = ItemImage
        fields = ['image']

    def clean_image(self):
        image = self.cleaned_data.get('image')
        # 只有新上传的文件需要规范化；未重新上传时 Field.clean 会把已存储
        # 的 FieldFile 原样带回来，重编码只会白白损失画质。
        if not isinstance(image, UploadedFile):
            return image
        try:
            return normalize_item_image(image)
        except ItemImageLimitError:
            raise forms.ValidationError(
                '图片过大：单张不能超过 10 MB 或 2000 万像素。'
            )
        except Exception:
            # Pillow 的异常可能携带路径或解码细节；用户只需要知道下一步该
            # 换哪一张图，不需要看见底层库的实现。
            raise forms.ValidationError('图片处理失败，请换一张清晰的图片再试。')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class ReportForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = Report
        fields = ['reason', 'detail']
        widgets = {
            'reason': forms.Select(attrs={'class': 'form-select'}),
            'detail': forms.Textarea(attrs={'rows': 5, 'placeholder': '请描述你发现的问题，帮助我们更快完成审核。'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['reason'].widget.attrs['class'] = 'form-select'


ItemImageFormSet = forms.inlineformset_factory(
    Item, ItemImage, form=ItemImageForm, extra=3, max_num=5, can_delete=True
)


class ReportReviewForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = Report
        fields = ['status', 'review_note']
        widgets = {
            'status': forms.Select(attrs={'class': 'form-select'}),
            'review_note': forms.Textarea(attrs={
                'rows': 5,
                'placeholder': '记录核查依据、处理结果以及后续建议。',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['status'].widget.attrs['class'] = 'form-select'


class OrderForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = Order
        fields = ['meeting_location', 'buyer_note']
        widgets = {
            'meeting_location': forms.Select(attrs={'class': 'form-select'}),
            'buyer_note': forms.Textarea(attrs={'rows': 4, 'placeholder': '例如：周三晚课后在图书馆东门见面。'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['meeting_location'].widget.attrs['class'] = 'form-select'
        self.fields['meeting_location'].queryset = CampusLocation.objects.filter(is_active=True)
        self.fields['meeting_location'].empty_label = '沿用商品交易地点'


class DeliveryCodeForm(forms.Form):
    code = forms.CharField(
        label='交付确认码',
        min_length=6,
        max_length=6,
        strip=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'inputmode': 'numeric',
            'autocomplete': 'one-time-code',
            'placeholder': '输入买家提供的 6 位数字',
        }),
        help_text='确认码只用于核对当面交付，不要在公开留言中发送。',
    )

    def clean_code(self):
        code = self.cleaned_data['code']
        if not code.isdigit():
            raise forms.ValidationError('交付确认码必须是 6 位数字。')
        return code


class MeetingAppointmentForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = MeetingAppointment
        fields = ['start_at', 'end_at', 'location']
        widgets = {
            'start_at': forms.DateTimeInput(
                format='%Y-%m-%dT%H:%M',
                attrs={'class': 'form-control', 'type': 'datetime-local'},
            ),
            'end_at': forms.DateTimeInput(
                format='%Y-%m-%dT%H:%M',
                attrs={'class': 'form-control', 'type': 'datetime-local'},
            ),
            'location': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.service_hours_notice = ''
        self.fields['start_at'].input_formats = ['%Y-%m-%dT%H:%M']
        self.fields['end_at'].input_formats = ['%Y-%m-%dT%H:%M']
        location_queryset = CampusLocation.objects.filter(is_active=True)
        if self.instance and self.instance.location_id:
            location_queryset = CampusLocation.objects.filter(
                Q(is_active=True) | Q(pk=self.instance.location_id),
            )
        self.fields['location'].queryset = location_queryset
        self.fields['location'].required = False
        self.fields['start_at'].help_text = '建议预留至少 15 分钟，时间以东八区显示。'
        self.fields['end_at'].help_text = '单次交付安排最长 12 小时。'

    def clean(self):
        cleaned_data = super().clean()
        start_at = cleaned_data.get('start_at')
        end_at = cleaned_data.get('end_at')
        if not start_at or not end_at:
            return cleaned_data
        if timezone.is_naive(start_at):
            start_at = timezone.make_aware(start_at)
            cleaned_data['start_at'] = start_at
        if timezone.is_naive(end_at):
            end_at = timezone.make_aware(end_at)
            cleaned_data['end_at'] = end_at
        if end_at <= start_at:
            self.add_error('end_at', '结束时间必须晚于开始时间。')
            return cleaned_data
        now = timezone.now()
        if start_at < now + timedelta(minutes=15):
            self.add_error('start_at', '开始时间至少应晚于当前时间 15 分钟。')
        if start_at > now + timedelta(days=60):
            self.add_error('start_at', '最多只能安排未来 60 天内的时间。')
        if end_at - start_at > timedelta(hours=12):
            self.add_error('end_at', '单次交付安排不能超过 12 小时。')
        location = cleaned_data.get('location')
        if location:
            service_evaluation = evaluate_location_service_window(
                location, start_at=start_at, end_at=end_at,
            )
            if service_evaluation.state == 'closed':
                if service_evaluation.has_exception:
                    exception_reason = '；'.join(service_evaluation.exception_reasons)
                    self.service_hours_notice = (
                        f'「{location.name}」当天开放安排有单日例外（{exception_reason}），'
                        '所选时间不在例外时段内，请自行确认或调整安排。'
                    )
                else:
                    self.service_hours_notice = (
                        f'所选时间不在「{location.name}」登记开放时段（{service_evaluation.summary}）内，'
                        '请自行确认临时开放、假期调整或现场门禁。'
                    )
            elif not service_evaluation.is_registered:
                self.service_hours_notice = (
                    f'「{location.name}」未登记每周开放时段，请自行确认现场开放情况。'
                )
        return cleaned_data


class MeetingIncidentForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = MeetingIncident
        fields = ['reason', 'detail']
        widgets = {
            'reason': forms.Select(attrs={'class': 'form-select'}),
            'detail': forms.Textarea(attrs={
                'class': 'form-control', 'rows': 4,
                'placeholder': '请描述约定时间、到场情况和你希望平台核实的内容。',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['detail'].help_text = '请尽量提供客观时间线，不要填写密码或其他敏感信息。'
        self.fields['detail'].min_length = 10



class MeetingIncidentReviewForm(StyledModelFormMixin, forms.ModelForm):
    """The first staff-facing form for a meeting incident.

    Incidents could be reported by users from day one, but only ever reviewed
    through the Django admin. This form brings them onto the same footing as
    reports and disputes, so one workbench can cover all three queues.
    """

    class Meta:
        model = MeetingIncident
        fields = ['status', 'resolution_note']
        widgets = {
            'status': forms.Select(attrs={'class': 'form-select'}),
            'resolution_note': forms.Textarea(attrs={
                'rows': 5,
                'placeholder': '记录到场登记、时间线核实结果和处理意见。',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 与争议处理保持一致：前台只做结论，不提供"转处理中"这种中间态，
        # 避免同一个事项在不同队列出现不同的状态流转规则。
        self.fields['status'].choices = [
            choice for choice in self.fields['status'].choices
            if choice[0] in {'resolved', 'dismissed'}
        ]
        self.fields['status'].widget.attrs['class'] = 'form-select'


class MeetingResponseReminderReviewForm(
    StyledModelFormMixin, forms.ModelForm,
):
    """记录一次人工核对；备注保留现场判断依据。"""

    data_issue_reason = forms.ChoiceField(
        label='数据异常类型', required=False,
        choices=MeetingResponseReminderReview.DATA_ISSUE_REASON_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
        help_text='仅“数据异常”需要选择，其他结论会自动清空。',
    )
    note = forms.CharField(
        label='复核说明', required=False, max_length=1000,
        widget=forms.Textarea(attrs={
            'rows': 3,
            'placeholder': '记录已核实的沟通、数据异常或继续等待的依据。',
        }),
        help_text='最多 1000 字。除“已处理”外，请填写核对依据。',
    )
    next_review_at = forms.DateTimeField(
        label='下次复查时间', required=False,
        input_formats=('%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S'),
        widget=forms.DateTimeInput(
            format='%Y-%m-%dT%H:%M',
            attrs={'type': 'datetime-local'},
        ),
        help_text='继续等待或数据异常时必须填写，并晚于当前时间。',
    )

    class Meta:
        model = MeetingResponseReminderReview
        fields = [
            'outcome', 'data_issue_reason', 'next_review_at', 'note',
        ]
        widgets = {
            'outcome': forms.Select(attrs={'class': 'form-select'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        outcome = cleaned_data.get('outcome')
        reason = cleaned_data.get('data_issue_reason') or ''
        next_review_at = cleaned_data.get('next_review_at')
        note = (cleaned_data.get('note') or '').strip()
        cleaned_data['note'] = note
        if outcome and outcome != 'resolved' and not note:
            self.add_error(
                'note', '继续等待、数据异常或无需跟进时，请填写核对依据。',
            )
        if outcome == 'data_issue':
            if not reason:
                self.add_error(
                    'data_issue_reason', '标记数据异常时，请选择异常类型。',
                )
        else:
            cleaned_data['data_issue_reason'] = ''
        if outcome in MeetingResponseReminderReview.FOLLOW_UP_OUTCOMES:
            if next_review_at is None:
                self.add_error(
                    'next_review_at',
                    '继续等待或数据异常时，请安排下次复查时间。',
                )
            elif next_review_at <= timezone.now():
                self.add_error(
                    'next_review_at', '下次复查时间必须晚于当前时间。',
                )
        else:
            cleaned_data['next_review_at'] = None
        return cleaned_data


class RatingForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = Rating
        fields = ['score', 'comment']
        widgets = {
            'score': forms.Select(attrs={'class': 'form-select'}),
            'comment': forms.Textarea(attrs={'rows': 4, 'placeholder': '分享这次交易的体验，帮助其他同学做出判断。'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['score'].widget.attrs['class'] = 'form-select'
        self.fields['comment'].help_text = '可以分享沟通是否顺畅、描述是否准确、交付是否按约定完成等信息。'


class SavedSearchForm(StyledModelFormMixin, forms.ModelForm):
    notify_frequency = forms.ChoiceField(
        label='提醒频率', choices=SavedSearch.FREQUENCY_CHOICES,
        initial='instant', required=False,
    )

    max_matches_per_notice = forms.IntegerField(
        label='单次最多提醒条数', min_value=1, max_value=9, initial=3, required=False,
    )
    quiet_until = forms.DateTimeField(
        label='临时静默至', required=False,
        widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}),
        help_text='留空表示不静默；到时间后自动恢复提醒。',
    )

    def clean_notify_frequency(self):
        # 商品页的保存关注卡片只收集名称，频率稍后在「关注的搜索」里调整；
        # 缺省时回落到模型默认值，避免必填校验把真实用户卡在商品页。
        return self.cleaned_data.get('notify_frequency') or SavedSearch._meta.get_field('notify_frequency').default

    class Meta:
        model = SavedSearch
        fields = [
            'name', 'query', 'condition', 'category', 'location', 'min_price', 'max_price',
            'notify_frequency', 'max_matches_per_notice', 'quiet_until',
        ]
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': '例如：图书馆附近的考研资料', 'aria-label': '关注搜索名称'}),
            'query': forms.HiddenInput(),
            'condition': forms.HiddenInput(),
            'category': forms.HiddenInput(),
            'location': forms.HiddenInput(),
            'min_price': forms.HiddenInput(),
            'max_price': forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['category'].queryset = Category.objects.all()
        self.fields['location'].queryset = CampusLocation.objects.filter(is_active=True)

    def clean(self):
        cleaned_data = super().clean()
        has_criteria = any((
            bool(cleaned_data.get('query')),
            bool(cleaned_data.get('condition')),
            cleaned_data.get('category') is not None,
            cleaned_data.get('location') is not None,
            cleaned_data.get('min_price') is not None,
            cleaned_data.get('max_price') is not None,
        ))
        if not has_criteria:
            raise forms.ValidationError('至少保留一个搜索条件，才能创建关注提醒。')
        min_price = cleaned_data.get('min_price')
        max_price = cleaned_data.get('max_price')
        if min_price is not None and max_price is not None and min_price > max_price:
            self.add_error('max_price', '最高价格不能低于最低价格。')
        return cleaned_data


class DisputeForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = OrderDispute
        fields = ['reason', 'detail']
        widgets = {
            'reason': forms.Select(attrs={'class': 'form-select'}),
            'detail': forms.Textarea(attrs={
                'rows': 6,
                'placeholder': '请描述发生了什么、你希望平台如何协助处理。',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['reason'].widget.attrs['class'] = 'form-select'


class DisputeEvidenceForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = OrderDisputeEvidence
        fields = ['attachment', 'note']
        widgets = {
            'attachment': forms.ClearableFileInput(attrs={
                'accept': '.jpg,.jpeg,.png,.webp,.pdf',
            }),
            'note': forms.TextInput(attrs={
                'placeholder': '例如：交付现场照片、商品瑕疵截图或沟通记录。',
            }),
        }
        help_texts = {
            'attachment': '支持 JPG、PNG、WebP 或 PDF，单个文件不超过 5 MB。',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class DisputeResolutionForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = OrderDispute
        fields = ['status', 'resolution_note']
        widgets = {
            'status': forms.Select(attrs={'class': 'form-select'}),
            'resolution_note': forms.Textarea(attrs={
                'rows': 5,
                'placeholder': '记录核实结果、处理依据和后续建议。',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['status'].choices = [
            choice for choice in self.fields['status'].choices
            if choice[0] in {'resolved', 'rejected'}
        ]
        self.fields['status'].widget.attrs['class'] = 'form-select'


class LostFoundPostForm(StyledModelFormMixin, forms.ModelForm):
    # 照片不是 LostFoundPost 的字段：一条记录只有一张图，单独一行放在
    # LostFoundImage 里，表单这边只负责接收。取舍见 LostFoundImage 的说明。
    photo = forms.ImageField(
        label='物品照片', required=False,
        # 移除已有照片走 remove_photo 复选框；widget 自带的“Clear”复选框
        # 会和这个产品级入口打架，改用纯文件输入。
        widget=forms.FileInput(attrs={'accept': 'image/*'}),
        help_text='可选。只拍物品本身，不要拍到校园卡、学生证、身份证、宿舍门牌或他人正脸。',
    )
    remove_photo = forms.BooleanField(
        label='移除当前照片', required=False,
        help_text='勾选后保存即删除照片，记录本身保留。',
    )

    class Meta:
        model = LostFoundPost
        fields = [
            'post_type', 'title', 'description', 'category', 'location',
            'occurred_at', 'expires_at', 'identifying_features',
        ]
        widgets = {
            'post_type': RadioCardGroup(),
            'title': forms.TextInput(attrs={'placeholder': '例如：在图书馆三楼遗失黑色水杯'}),
            'description': forms.Textarea(attrs={
                'rows': 6,
                'placeholder': '描述物品用途、发现经过和方便核验的信息。不要在公开描述中写出全部隐私特征。',
            }),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'location': forms.Select(attrs={'class': 'form-select'}),
            'occurred_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
            'expires_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
            'identifying_features': forms.TextInput(attrs={
                'placeholder': '例如：杯身底部有蓝色贴纸（可选）',
            }),
        }
        help_texts = {
            'post_type': '“我丢失了”用于寻找失物，“我捡到了”用于寻找失主。',
            'location': '地点只用于匹配和筛选，不代表公开联系方式。',
            'identifying_features': '建议保留一部分特征用于核验，不要把全部细节公开。',
            'expires_at': '超过截止时间后，记录会从公开列表隐藏。',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Django 给「必填又没有默认值」的选择字段自动补一个空选项，单选渲染出来
        # 就是一条孤零零的「---------」，看起来像没选东西；这里已经是必填单选，
        # 空选项只会添乱。
        self.fields['post_type'].choices = [
            choice for choice in self.fields['post_type'].choices
            if choice[0] != ''
        ]
        self.fields['category'].queryset = Category.objects.all()
        self.fields['category'].empty_label = '请选择分类（可选）'
        self.fields['location'].queryset = CampusLocation.objects.filter(is_active=True)
        self.fields['location'].empty_label = '请选择发生地点（可选）'
        if not self.instance.pk:
            now = timezone.now().replace(second=0, microsecond=0)
            self.initial.setdefault('occurred_at', now)
            self.initial.setdefault('expires_at', now + timezone.timedelta(days=30))
        # 移除勾选框只在已经有照片时才有意义：没有照片时勾它等于什么都没做，
        # 却会让用户以为完成了一次删除。编辑表单直接把这个字段摘掉。
        if not getattr(self.instance, 'image', None):
            del self.fields['remove_photo']

    def clean(self):
        cleaned_data = super().clean()
        occurred_at = cleaned_data.get('occurred_at')
        expires_at = cleaned_data.get('expires_at')
        if occurred_at is not None:
            if timezone.is_naive(occurred_at):
                occurred_at = timezone.make_aware(occurred_at)
                cleaned_data['occurred_at'] = occurred_at
            if occurred_at > timezone.now() + timezone.timedelta(minutes=5):
                self.add_error('occurred_at', '发生时间不能晚于当前时间。')
        if expires_at is not None:
            if timezone.is_naive(expires_at):
                expires_at = timezone.make_aware(expires_at)
                cleaned_data['expires_at'] = expires_at
            if expires_at <= timezone.now():
                self.add_error('expires_at', '截止时间必须晚于当前时间。')
            elif expires_at > timezone.now() + timezone.timedelta(days=90):
                self.add_error('expires_at', '截止时间不能超过 90 天。')
        photo = cleaned_data.get('photo')
        # 只有新上传的文件需要规范化；未重新上传时这里拿到的是已存储的
        # FieldFile，保持原样交给视图，避免每次编辑都重编码。
        if isinstance(photo, UploadedFile):
            try:
                cleaned_data['photo'] = normalize_item_image(photo)
            except ItemImageLimitError:
                # 文案与商品图片完全一致：两条上传链路共用同一套硬上限，
                # 报出两个不同的数字只会让人以为失物招领另有规矩。
                self.add_error('photo', '图片过大：单张不能超过 10 MB 或 2000 万像素。')
            except Exception:
                # Pillow 的异常可能携带路径或解码细节；用户只需要知道下一步该
                # 换哪一张图，不需要看见底层库的实现。
                self.add_error('photo', '图片处理失败，请换一张清晰的图片再试。')
        return cleaned_data


class LostFoundLeadForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = LostFoundLead
        fields = ['related_post', 'message']
        widgets = {
            'related_post': forms.Select(attrs={'class': 'form-select'}),
            'message': forms.Textarea(attrs={
                'rows': 4,
                'placeholder': '描述你掌握的线索、核验方式或方便联系的时间。不要在这里填写敏感联系方式。',
            }),
        }
        help_texts = {
            'related_post': '如果你也发布过对应记录，可以一并关联，方便双方核验。',
            'message': '线索只会发送给原记录发布者，确认前不会公开展示。',
        }

    def __init__(self, *args, post=None, **kwargs):
        super().__init__(*args, **kwargs)
        queryset = LostFoundPost.objects.filter(status='active').select_related('reporter')
        if post is not None:
            queryset = queryset.filter(post_type='found' if post.post_type == 'lost' else 'lost').exclude(pk=post.pk)
        self.fields['related_post'].queryset = queryset
        self.fields['related_post'].empty_label = '不关联其他记录（可选）'


class LostFoundReportForm(StyledModelFormMixin, forms.ModelForm):
    """What a reader can tell the operators about a lost-and-found record.

    The reason list is not a copy of ``ReportForm``'s. A listing can be reported
    for being spammy; a lost-and-found record has two harms of its own that a
    listing cannot have - someone pretending to be the owner, and a photo that
    shows somebody else's campus card. Both are the reason this queue exists.
    """

    class Meta:
        model = LostFoundReport
        fields = ['reason', 'detail']
        widgets = {
            'reason': forms.Select(attrs={'class': 'form-select'}),
            'detail': forms.Textarea(attrs={
                'rows': 5,
                'placeholder': '说明你看到的问题，例如冒名者的说法与记录哪里对不上。不要在这里填写他人隐私。',
            }),
        }
        help_texts = {
            'detail': '举报只提交给管理员，不会公开你的身份，也不会转告被举报的发布者。',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['reason'].widget.attrs['class'] = 'form-select'


class LostFoundReportReviewForm(StyledModelFormMixin, forms.ModelForm):
    """The operator's verdict on one report.

    Only the verdict and the note are editable. The reason and the detail stay
    exactly as the reporter wrote them: rewriting a report's content would turn
    the audit trail into whatever the reviewer remembered.
    """

    class Meta:
        model = LostFoundReport
        fields = ['status', 'review_note']
        widgets = {
            'status': forms.Select(attrs={'class': 'form-select'}),
            'review_note': forms.Textarea(attrs={
                'rows': 5,
                'placeholder': '记录核查依据与处理结果。这段说明会反馈给举报人。',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['status'].widget.attrs['class'] = 'form-select'


class DemandPostForm(StyledModelFormMixin, forms.ModelForm):
    class Meta:
        model = DemandPost
        fields = ['title', 'description', 'category', 'location', 'min_price', 'max_price', 'expires_at']
        widgets = {
            'title': forms.TextInput(attrs={'placeholder': '例如：求一台适合宿舍使用的显示器'}),
            'description': forms.Textarea(attrs={'rows': 6, 'placeholder': '描述品牌、规格、新旧程度、预算和交易要求。'}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'location': forms.Select(attrs={'class': 'form-select'}),
            'min_price': forms.NumberInput(attrs={'min': '0', 'step': '0.01', 'placeholder': '可选'}),
            'max_price': forms.NumberInput(attrs={'min': '0', 'step': '0.01', 'placeholder': '可选'}),
            'expires_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
        }
        help_texts = {
            'location': '填写方便见面的区域，卖家可以据此判断是否方便交付。',
            'expires_at': '超过截止时间后，求购信息会自动从公开列表中隐藏。',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['category'].queryset = Category.objects.all()
        self.fields['category'].empty_label = '请选择分类（可选）'
        self.fields['location'].queryset = CampusLocation.objects.filter(is_active=True)
        self.fields['location'].empty_label = '请选择期望地点（可选）'
        if not self.instance.pk and not self.initial.get('expires_at'):
            from django.utils import timezone
            self.initial['expires_at'] = (timezone.now() + timezone.timedelta(days=30)).replace(second=0, microsecond=0)

    def clean(self):
        cleaned_data = super().clean()
        min_price = cleaned_data.get('min_price')
        max_price = cleaned_data.get('max_price')
        if min_price is not None and max_price is not None and min_price > max_price:
            self.add_error('max_price', '最高预算不能低于最低预算。')
        expires_at = cleaned_data.get('expires_at')
        if expires_at is not None:
            from django.utils import timezone
            if timezone.is_naive(expires_at):
                expires_at = timezone.make_aware(expires_at)
                cleaned_data['expires_at'] = expires_at
            if expires_at <= timezone.now():
                self.add_error('expires_at', '截止时间必须晚于当前时间。')
            elif expires_at > timezone.now() + timezone.timedelta(days=90):
                self.add_error('expires_at', '截止时间不能超过 90 天。')
        return cleaned_data
