from urllib.parse import urlsplit

from django import forms
from django.core.validators import URLValidator

from .models import ModelConfig
from .pdf import extract_pdf


class TextForm(forms.Form):
    text = forms.CharField(label="简历正文", strip=False, widget=forms.Textarea)

    def clean_text(self):
        text = self.cleaned_data["text"]
        if not text.strip():
            raise forms.ValidationError("请输入有效正文。")
        return text


class ImportForm(forms.Form):
    title = forms.CharField(label="初稿名称", max_length=180, required=False,
                            widget=forms.TextInput(attrs={"placeholder": "可选，默认使用文件名或正文首行"}))
    pdf = forms.FileField(label="上传文本型 PDF", required=False,
                          widget=forms.FileInput(attrs={"accept": ".pdf,application/pdf"}))
    text = forms.CharField(label="或粘贴简历初稿", strip=False, required=False, widget=forms.Textarea)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        upload = data.get("pdf")
        if bool(upload) == bool(data["text"].strip()):
            raise forms.ValidationError("请选择一种导入方式，上传 PDF 或粘贴非空文本。")
        if upload:
            data["text"] = extract_pdf(upload)
        if not data["title"]:
            data["title"] = upload.name[:180] if upload else data["text"].strip().splitlines()[0][:40]
        return data


class JobForm(TextForm):
    title = forms.CharField(label="岗位名称", max_length=160)
    company = forms.CharField(label="公司名称", max_length=160)
    link = forms.URLField(label="岗位链接（可选）", required=False, max_length=1000,
                          assume_scheme="https", validators=[URLValidator(schemes=["https", "http"])])
    text = forms.CharField(label="JD 原文", strip=False, widget=forms.Textarea)
    field_order = ["title", "company", "link", "text"]


def clean_base_url_value(value):
    value = value.rstrip("/")
    parsed = urlsplit(value)
    try:
        if parsed.port == 0:
            raise ValueError
    except ValueError:
        raise forms.ValidationError("请填写有效的端口号。")
    if (parsed.scheme not in ("http", "https") or parsed.username is not None
            or parsed.query or parsed.fragment or "\\" in value):
        raise forms.ValidationError("请使用 HTTP(S) 地址，不要包含凭据、参数或片段。")
    if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise forms.ValidationError("仅本机模型可使用 HTTP，其他服务请使用 HTTPS。")
    return value


def clean_api_key_value(key):
    if key and (not key.isascii() or not key.isprintable()):
        raise forms.ValidationError("请检查密钥格式。")
    return key


class ModelEndpointFormMixin:
    def clean_base_url(self):
        return clean_base_url_value(self.cleaned_data["base_url"])

    def clean_api_key(self):
        return clean_api_key_value(self.cleaned_data["api_key"])

    def clean(self):
        data = super().clean()
        if data.get("clear_key") and data.get("api_key"):
            raise forms.ValidationError("请只选择替换或清除密钥。")
        return data


class ConfigForm(ModelEndpointFormMixin, forms.ModelForm):
    base_url = forms.URLField(label="接口地址（Base URL）", assume_scheme="https", max_length=500,
                              help_text="包含版本路径，例如 http://127.0.0.1:11434/v1。云端请使用 HTTPS。")
    api_key = forms.CharField(label="API Key", required=False, max_length=4096,
                              widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    clear_key = forms.BooleanField(label="清除已保存的密钥", required=False)

    class Meta:
        model = ModelConfig
        fields = ["base_url", "model", "api_key", "clear_key", "enabled"]
        help_texts = {"model": "可从列表选择，也可手动填写服务提供的模型标识，例如 qwen3:8b。"}

    def clean(self):
        data = super().clean()
        if (self.instance.encrypted_key and "base_url" in self.changed_data
                and not data.get("api_key") and not data.get("clear_key")):
            raise forms.ValidationError("更换接口地址时，请重新输入或清除密钥。")
        return data


class ModelCatalogForm(ModelEndpointFormMixin, forms.Form):
    base_url = forms.URLField(assume_scheme="https", max_length=500)
    api_key = forms.CharField(required=False, max_length=4096)
    clear_key = forms.BooleanField(required=False)
