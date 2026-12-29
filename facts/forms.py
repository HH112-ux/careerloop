from django import forms

from workspace.models import JobVersion, ResumeVersion

from .models import Category
from .services import current_documents


class DraftForm(forms.Form):
    category = forms.ChoiceField(label="类别", choices=Category.choices)
    text = forms.CharField(label="事实内容", widget=forms.Textarea(attrs={"rows": 3}))


class SplitForm(DraftForm):
    second_category = forms.ChoiceField(label="另一项类别", choices=Category.choices)
    second_text = forms.CharField(label="另一项内容", widget=forms.Textarea(attrs={"rows": 3}))


class SelectionForm(forms.Form):
    resume = forms.TypedChoiceField(label="目标简历", coerce=int)
    jd = forms.TypedChoiceField(label="目标岗位", coerce=int)

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, model in (("resume", ResumeVersion), ("jd", JobVersion)):
            choices = [("", "请选择")]
            for v in current_documents(model, user).select_related("record").defer("text"):
                title = v.record.title if name == "resume" else f"{v.company} · {v.title}"
                choices.append((v.pk, f"{title} · 第 {v.number} 版（#{v.record_id}）"))
            self.fields[name].choices = choices
