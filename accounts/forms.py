from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User

from .models import CampusDomain, CampusVerification

from django.core.files.uploadedfile import UploadedFile

from .image_processing import AvatarImageLimitError, normalize_avatar_image
from .models import Profile


class StyledFormMixin:
    def _style_fields(self):
        for field in self.fields.values():
            field.widget.attrs.setdefault('class', 'form-control')


class UserRegisterForm(StyledFormMixin, UserCreationForm):
    email = forms.EmailField(label='邮箱')

    class Meta:
        model = User
        fields = ['username', 'email', 'password1', 'password2']
        labels = {'username': '用户名', 'password1': '密码', 'password2': '确认密码'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style_fields()
        autocomplete_map = {
            'username': 'username',
            'email': 'email',
            'password1': 'new-password',
            'password2': 'new-password',
        }
        for field_name, autocomplete in autocomplete_map.items():
            self.fields[field_name].widget.attrs.setdefault('autocomplete', autocomplete)


class StyledAuthenticationForm(StyledFormMixin, AuthenticationForm):
    """登录表单：补齐浏览器密码管理器依赖的 autocomplete 语义。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style_fields()
        self.fields['username'].widget.attrs.setdefault('autocomplete', 'username')
        self.fields['password'].widget.attrs.setdefault('autocomplete', 'current-password')


class UserUpdateForm(StyledFormMixin, forms.ModelForm):
    email = forms.EmailField(label='邮箱')

    class Meta:
        model = User
        fields = ['username', 'email']
        labels = {'username': '用户名', 'email': '邮箱'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style_fields()
        autocomplete_map = {
            'username': 'username',
            'email': 'email',
        }
        for field_name, autocomplete in autocomplete_map.items():
            self.fields[field_name].widget.attrs.setdefault('autocomplete', autocomplete)


class ProfileUpdateForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Profile
        fields = ['avatar', 'bio', 'student_id', 'wechat', 'phone']
        labels = {'avatar': '头像', 'bio': '个人简介', 'student_id': '学号', 'wechat': '微信', 'phone': '电话'}
        widgets = {
            # 纯文件输入：清除复选框会把 False 写进头像路径，产品也不提供
            # “清除头像”入口（未上传时自动回落默认头像）。
            'avatar': forms.FileInput(attrs={'accept': 'image/*'}),
            'bio': forms.Textarea(attrs={'rows': 4, 'placeholder': '介绍一下自己吧～'}),
        }
        help_texts = {
            'avatar': '建议使用正方形图片；上传后会自动压缩为 512×512 的 WebP。',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style_fields()

    def clean_avatar(self):
        avatar = self.cleaned_data.get('avatar')
        # False means “clear”, and ModelForm passes the stored path back when
        # no new file was chosen. Only fresh uploads should be normalized.
        if not isinstance(avatar, UploadedFile):
            return avatar
        try:
            return normalize_avatar_image(avatar)
        except AvatarImageLimitError:
            raise forms.ValidationError(
                '头像过大：不能超过 5 MB 或 2000 万像素。'
            )
        except Exception:
            # Pillow 可能会携带本地路径或解码器细节；提示只指向下一步。
            raise forms.ValidationError('头像处理失败，请换一张清晰的图片再试。')


class CampusVerificationForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = CampusVerification
        fields = ['campus_email']
        labels = {'campus_email': '校园邮箱'}
        widgets = {
            'campus_email': forms.EmailInput(attrs={
                'placeholder': '例如：name@university.edu.cn',
                'autocomplete': 'email',
            }),
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self._style_fields()
        self.fields['campus_email'].help_text = '验证链接会发送到这个邮箱。平台只保存邮箱、认证状态和不可逆的令牌哈希。'

    def clean_campus_email(self):
        email = self.cleaned_data['campus_email'].strip().lower()
        domain = email.rsplit('@', 1)[-1]
        domain_record = CampusDomain.objects.filter(domain=domain, is_active=True).first()
        if not domain_record:
            raise forms.ValidationError('暂不支持该邮箱域名，请联系管理员配置校园邮箱域名。')
        duplicate = CampusVerification.objects.filter(campus_email__iexact=email).exclude(user=self.user).first()
        if duplicate:
            raise forms.ValidationError('这个校园邮箱已经绑定了其他账号。')
        self.domain_record = domain_record
        return email
