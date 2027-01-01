"""AC03/AC15: explicit JD coverage and evidence for individual claims."""
import json
from dataclasses import replace

from django.urls import reverse

from rewriting.services import match_focus

from .analysis import InvalidAnalysis, validate_analysis
from .models import MatchEvidence, MatchRun
from .samples import J2, example
from .tests import FakeProvider, MatchCase, base_analysis


class ClaimEvidenceTests(MatchCase):
    def test_explicit_requirements_need_corresponding_items_and_questions(self):
        inputs = example(J2)
        result = base_analysis(inputs.facts[0]["fact_version_id"])
        items, questions = result["items"][:3], result["questions"][:2]
        full = result | {"items": items, "questions": questions}
        self.assertEqual(validate_analysis(json.dumps(full), inputs)["questions"], questions)
        for label, returned, asked, code in (
            ("omitted bonus", items[:2], questions[:1], "missing_requirement"),
            ("omitted question", items, questions[:1], "missing_question"),
            ("promoted bonus", items[:2] + [items[2] | {"kind": "hard"}], questions, "missing_requirement"),
            ("inferred bonus", items[:2] + [items[2] | {"kind": "inferred"}], questions, "missing_requirement"),
            ("duplicate", items[:2] + [items[1]], questions, "missing_requirement"),
            # The first quote spans both hard conditions, but the item only covers SQL.
            ("omitted hard", [items[0], items[2]], [questions[1] | {"requirement_index": 1}], "missing_requirement"),
        ):
            with self.subTest(label=label):
                with self.assertRaises(InvalidAnalysis) as caught:
                    validate_analysis(json.dumps(full | {"items": returned, "questions": asked}), inputs)
                self.assertEqual(caught.exception.code, code)

    def test_skill_lists_require_each_subject_but_descriptive_lists_do_not(self):
        inputs = example(J2)
        skills = ("Vue.js", "数据建模", "Power BI", "Rust")
        for prefix, kind in (("熟悉", "hard"), ("要求", "hard"), ("掌握", "hard"), ("加分项：熟悉", "bonus")):
            jd = prefix + " Vue.js、数据建模、Power BI 与 Rust。团队熟悉 Java、Go。熟悉后可参与项目。"
            current = replace(inputs, job=inputs.job | {"text": jd})
            for omitted in (None, *skills):
                with self.subTest(prefix=prefix, omitted=omitted):
                    items = [dict(kind=kind, requirement=s, jd_quote=s, conclusion="insufficient",
                                  reason="尚缺经历说明。", evidence=[]) for s in skills if s != omitted]
                    questions = [dict(requirement_index=i, question=f"使用过{item['requirement']}吗？", why="核对经历。")
                                 for i, item in enumerate(items)]
                    response = json.dumps(dict(items=items, questions=questions, risks=[], next_steps=[]))
                    if omitted is None:
                        self.assertEqual(validate_analysis(response, current)["items"], items)
                    else:
                        with self.assertRaises(InvalidAnalysis) as caught:
                            validate_analysis(response, current)
                        self.assertEqual(caught.exception.code, "missing_requirement")

    def test_bonus_list_needs_distinct_subjects_even_with_a_shared_quote(self):
        inputs = example(J2)
        jd = "加分项：日语口译、工业机器人调试。"
        inputs = replace(inputs, job=inputs.job | {"text": jd})
        data = base_analysis(inputs.facts[0]["fact_version_id"])
        data["items"] = [data["items"][2] | {"requirement": skill, "jd_quote": jd, "reason": "尚缺经历说明。"}
                         for skill in ("日语口译", "工业机器人调试")]
        data["questions"] = [dict(requirement_index=i, question=f"是否做过{item['requirement']}？", why="需确认经历。")
                             for i, item in enumerate(data["items"])]
        self.assertEqual(len(validate_analysis(json.dumps(data), inputs)["items"]), 2)
        data["items"][1] = data["items"][0]
        with self.assertRaises(InvalidAnalysis) as caught:
            validate_analysis(json.dumps(data), inputs)
        self.assertEqual(caught.exception.code, "missing_requirement")

    def check_supplement(self, jd, requirement, fact, reason, valid, explanation="已核对确认记录。"):
        inputs = example(J2)
        version = inputs.facts[0] | {"text": fact}
        inputs = replace(inputs, job=inputs.job | {"text": jd}, facts=(version,))
        evidence = dict(fact_version_id=version["fact_version_id"], relation="supports",
                        resume_quote=None, explanation=explanation)
        item = dict(kind="hard", requirement=requirement, jd_quote=jd,
                    conclusion="experience_not_expressed", reason=reason, evidence=[evidence])
        response = json.dumps(dict(items=[item], questions=[], risks=[], next_steps=[]))
        if valid:
            self.assertEqual(validate_analysis(response, inputs)["items"][0]["reason"], reason)
        else:
            with self.assertRaises(InvalidAnalysis) as caught:
                validate_analysis(response, inputs)
            self.assertEqual(caught.exception.code, "ungrounded_claim")

    def test_attendance_claims_require_the_right_bound(self):
        for jd, fact, reason, valid in (
            ("每周至少四天", "每周最多实习三天。", "每周可实习三天，符合每周至少四天的要求，但简历未写明。", False),
            ("每周至少四天", "每周最多实习三天。", "每周最多三天，不能满足岗位要求。", True),
            ("每周至少四天", "每周最多实习三天。", "已确认事实写出三天，但正文没有表达", True),
            ("每周至少四天", "每周可实习五天。", "每周可实习五天，符合每周至少四天的要求。", True),
            ("每周至少四天", "每周最多实习四天。", "每周至少四天，已达标。", False),
            ("每周最多两天", "每周至少实习三天。", "每周三天，满足上限。", False),
            ("每周最多三天", "每周实习两天。", "每周两天，满足上限。", True),
            ("每周至少4天", "每周可出勤4天。", "每周4天，达到要求。", True),
            ("每周至少四天", "每月可实习四天。", "符合每周至少四天的要求。", False),
            ("每周至少四天", "岗位要求每周至少四天。", "符合每周至少四天的要求。", False),
            ("每周至少四天", "每周最多实习三天。", "每周最多三天，是否满足岗位要求仍待确认。", True),
        ):
            with self.subTest(fact=fact, reason=reason):
                self.check_supplement(jd, jd + "到岗", fact, reason, valid)
        self.check_supplement("每周至少四天", "每周至少四天到岗", "每周最多三天。",
                              "已确认事实写出三天。", False, "符合每周至少四天的要求。")

    def test_compound_claims_require_each_asserted_duty(self):
        requirement = "数据核对与周报整理"
        fact = "独立核对重复报名记录并向负责人解释口径。"
        summary = "已确认事实支持核对与整理经历，"
        claim = summary + "候选人做过数据核对和周报整理，但简历未写明。"
        for text, reason, valid in (
            (fact, claim, False),
            (fact, "候选人完成了上述职责。", False),
            (fact + "整理会议纪要。", claim, False),
            (fact + "没有整理过周报。", claim, False),
            (fact + "整理周报。", claim, True),
            (fact, "候选人做过数据核对，周报整理尚待确认。", True),
            (fact, "岗位要求数据核对与周报整理，已确认数据核对。", True),
            (fact, "已确认数据核对，没有做过周报整理。", False),
        ):
            with self.subTest(text=text, reason=reason):
                self.check_supplement("负责" + requirement, requirement, text, reason, valid)
        self.check_supplement("负责" + requirement, requirement, fact, summary + "正文未写明。",
                              False, "候选人还整理过周报。")

    def test_denial_needs_explicit_evidence_for_the_same_duty(self):
        requirement = "数据核对与周报整理"
        fact = "独立核对重复报名记录并向负责人解释口径。"
        claim = "已确认数据核对，没有做过周报整理。"
        for extra, reason, valid in (
            ("从未整理过周报。", claim, True),
            ("我没有做过周报整理。", claim, True),
            ("我没有整理过月报。", claim, False),
            ("简历未展示周报整理。", claim, False),
            ("没有证据表明做过周报整理。", claim, False),
            ("我整理过周报。", claim, False),
            ("", "已确认数据核对，从未整理过周报。", False),
            ("", "已确认数据核对，周报整理未参与。", False),
            ("", "已确认数据核对，简历未说明且本人未参与周报整理。", False),
            ("", "已确认数据核对，简历没有提及周报整理。", True),
            ("", "已确认数据核对，缺少周报整理的证据。", True),
            ("", "已确认数据核对，是否做过周报整理？", True),
        ):
            with self.subTest(extra=extra, reason=reason):
                self.check_supplement("负责" + requirement, requirement, fact + extra, reason, valid)
        self.check_supplement("负责" + requirement, requirement, fact,
                              "已确认数据核对，周报整理尚待确认。", False, "本人没做过周报整理。")

    def test_confirmed_answers_cannot_remain_unknown_or_be_asked_again(self):
        inputs = example(J2)
        schedule = inputs.facts[0] | {"fact_version_id": 41, "text": "每周最多实习三天"}
        job = "每周至少四天"
        item = dict(kind="hard", requirement=job, jd_quote=job,
                    conclusion="gap", reason="每周最多三天，未达到岗位下限。",
                    evidence=[dict(fact_version_id=41, relation="contradicts",
                                   resume_quote=None, explanation="已确认事实每周最多三天。")])
        def response(fact, item, question):
            current = replace(inputs, job=inputs.job | {"text": item["jd_quote"]}, facts=(fact,))
            value = dict(items=[item], questions=question, risks=[], next_steps=[])
            return validate_analysis(json.dumps(value, ensure_ascii=False), current)
        repeated = [dict(requirement_index=0, question="能否每周保证四天实习？", why="再次核实天数。")]
        with self.assertRaises(InvalidAnalysis) as caught:
            response(schedule, item, repeated)
        self.assertEqual(caught.exception.code, "ungrounded_claim")
        partial = schedule | {"text": "每周可以实习三天"}
        self.assertEqual(response(partial, item, [])["items"][0]["conclusion"], "gap")
        insufficient = item | {"conclusion": "insufficient", "reason": "尚缺出勤信息。", "evidence": []}
        unanswered = schedule | {"text": "每周最多实习四天"}
        self.assertEqual(response(unanswered, insufficient,
                                  [dict(requirement_index=0, question="哪几天可以到岗？", why="细化时间安排。")])["items"][0]["conclusion"],
                         "insufficient")

        skill = inputs.facts[0] | {"fact_version_id": 42, "text": "没有 Python 使用经历"}
        inputs = replace(inputs, job=inputs.job | {"text": "Python 加分"})
        bonus = dict(kind="bonus", requirement="Python", jd_quote="Python 加分",
                     conclusion="gap", reason="本人确认没有 Python 使用经历。",
                     evidence=[dict(fact_version_id=42, relation="contradicts", resume_quote=None,
                                    explanation="仅确认没有使用经历。")])
        no_repeat = [dict(requirement_index=0, question="是否参加过 Python 培训？", why="培训经历仍未知。")]
        self.assertEqual(response(skill, bonus, no_repeat)["questions"], no_repeat)
        duplicate = [dict(requirement_index=0, question="是否有 Python 使用经历？", why="重新核实经历。")]
        with self.assertRaises(InvalidAnalysis) as caught:
            response(skill, bonus, duplicate)
        self.assertEqual(caught.exception.code, "ungrounded_claim")
        for wording in ("你用过 Python 吗？", "你用过 Python 没有？", "你是否使用过 Python？"):
            with self.subTest(wording=wording):
                with self.assertRaises(InvalidAnalysis):
                    response(skill, bonus, [dict(requirement_index=0, question=wording, why="再次核对使用经历。")])
        widened = bonus | {"reason": "本人不具备 Python 技能。"}
        with self.assertRaises(InvalidAnalysis) as caught:
            response(skill, widened, [])
        self.assertEqual(caught.exception.code, "ungrounded_claim")
        truly_unknown = skill | {"text": "熟悉 Python 概念，尚未确认是否写过代码"}
        self.assertEqual(response(truly_unknown, insufficient, duplicate)["items"][0]["conclusion"], "insufficient")

        # Equivalent period wording means the same attendance-count question.
        for question in ("每星期能到岗四天吗？", "每礼拜可以出勤四天吗？"):
            with self.subTest(question=question):
                with self.assertRaises(InvalidAnalysis):
                    response(schedule, item, [dict(requirement_index=0, question=question, why="核对出勤天数。")])
        lead_time = [dict(requirement_index=0, question="每周排班需要提前几天确认？", why="核对排班提前量。")]
        self.assertEqual(response(schedule, item, lead_time)["questions"], lead_time)

        for question in ("每周最多可以到岗几天？", "每周最多可以到岗多少天？",
                         "每星期可以到岗几天？", "每周出勤几天？"):
            asked = [dict(requirement_index=0, question=question, why="核实可出勤时间。")]
            with self.subTest(question=question):
                with self.assertRaises(InvalidAnalysis) as caught:
                    response(schedule, item, asked)
                self.assertEqual(caught.exception.code, "ungrounded_claim")
                lower_only = schedule | {"text": "每周至少可实习两天"}
                self.assertEqual(response(lower_only, insufficient, asked)["questions"], asked)
        for question in ("每周实际排班几天？", "每周实际工作几天？", "每周具体哪几天到岗？",
                         "每周到岗需要提前几天确认？", "每月最多可以到岗几天？", "每周能工作多少小时？"):
            asked = [dict(requirement_index=0, question=question, why="核实其他安排。")]
            with self.subTest(question=question):
                self.assertEqual(response(schedule, item, asked)["questions"], asked)

        # Event attendance and explicit inference disclaimers do not have the
        # same predicate or scope as personal use/proficiency.
        event = [dict(requirement_index=0,
            question="是否参加过 Python 使用经历分享会？", why="核对活动参与情况。")]
        self.assertEqual(response(skill, bonus, event)["questions"], event)
        disclaimer = bonus | {"reason": "本人没有 Python 使用经历，无法据此认定其没有 Python 能力。"}
        self.assertEqual(response(skill, disclaimer, [])["items"][0]["reason"], disclaimer["reason"])
        for wording in ("本人没有 Python 相关能力。", "本人不具备使用 Python 的能力。"):
            with self.subTest(wording=wording):
                expanded = bonus | {"reason": wording}
                with self.assertRaises(InvalidAnalysis):
                    response(skill, expanded, [])

    def test_denied_use_needs_a_citation_and_does_not_establish_lack_of_skill(self):
        inputs = example(J2)
        fact = inputs.facts[0] | {"text": "没有 Python 使用经历"}
        inputs = replace(inputs, job=inputs.job | {"text": "Python 加分"}, facts=(fact,))
        item = dict(kind="bonus", requirement="Python", jd_quote="Python 加分",
                    conclusion="gap", reason="本人确认没有 Python 使用经历。",
                    evidence=[dict(fact_version_id=fact["fact_version_id"], relation="contradicts",
                                   resume_quote=None, explanation="仅否认使用经历。")])
        training = dict(requirement_index=0, question="是否参加过 Python 培训？", why="培训情况未知。")
        valid = dict(items=[item], questions=[training], risks=[], next_steps=[])
        missing = item | {"conclusion": "insufficient", "evidence": []}
        repeat = training | {"question": "您没有 Python 使用经历，是指其他项目中也没有相关经验？"}
        context_repeat = training | {"question": "在其他项目或学习中是否使用过？"}
        claim = "缺乏 Python 技能可能影响加分。"
        unknown_use = missing | {"reason": "尚不清楚是否有 Python 使用经历。"}
        for change in ({"items": [missing]}, {"items": [unknown_use]}, {"questions": [repeat]},
                       {"questions": [context_repeat]},
                       {"risks": [claim]}, {"next_steps": [claim]}):
            with self.subTest(change=change):
                with self.assertRaises(InvalidAnalysis) as caught:
                    validate_analysis(json.dumps(valid | change), inputs)
                self.assertEqual(caught.exception.code, "ungrounded_claim")

        unknown = missing | {"reason": "Python 熟练程度尚未确认。"}
        controls = valid | {
            "items": [unknown],
            "questions": [training | {"question": "目前的 Python 熟练程度如何？"}],
            "risks": ["缺乏 Python 技能的证据。", "不应据此推断缺乏 Python 技能。"],
        }
        self.assertEqual(validate_analysis(json.dumps(controls), inputs), controls)

    def test_sql_citation_cannot_establish_python_experience(self):
        self.check_unrelated_skill("Python", "已确认 Python 使用经历。")

    def test_sql_citation_cannot_establish_interpreting_experience(self):
        self.check_unrelated_skill("日语口译", "已确认候选人具备日语口译经验。")

    def check_unrelated_skill(self, skill, claim):
        self.manual_version.text = self.manual_version.text.replace("Python", skill)
        self.manual_version.save(update_fields=["text"])
        data = json.loads(json.dumps(base_analysis(self.fact_version.pk)).replace("Python", skill))
        previous, _ = self.start(provider=FakeProvider(json.dumps(data)))
        self.assertEqual(previous.items.get(kind="bonus").conclusion, "insufficient")
        original = match_focus(previous)
        data["items"][2].update(
            conclusion="evidenced", reason=claim, evidence=data["items"][0]["evidence"],
        )
        run, _ = self.start(provider=FakeProvider(json.dumps(data)), consent=False)

        self.assertEqual(run.status, MatchRun.Status.FAILED)
        self.assertEqual(run.error_code, "ungrounded_claim")
        self.assertFalse(run.items.exists())
        self.assertFalse(MatchEvidence.objects.filter(item__run=run).exists())
        self.assertNotContains(self.report(run), claim)
        self.assertEqual(match_focus(run), [])
        workbench = self.client.get(reverse("rewriting:workbench", args=[run.pk]))
        self.assertNotContains(workbench, claim)
        self.assertFalse(workbench.context.get("payload_preview"))
        self.assertEqual(match_focus(previous), original)
        self.assertContains(self.report(previous), f"未提供 {skill} 使用经历")

    def test_chinese_skill_controls(self):
        inputs = example(J2)
        fact = inputs.facts[0]
        for conclusion, relation, text in (
            ("evidenced", "supports", "在展会担任日语口译。"),
            ("experience_not_expressed", "supports", "为来访团提供日语口译。"),
            ("gap", "contradicts", "没有日语口译经验。"),
        ):
            with self.subTest(conclusion=conclusion):
                quote = text if conclusion == "evidenced" else None
                current = replace(inputs, job=inputs.job | {"text": "日语口译加分。"},
                                  resume_text=quote or inputs.resume_text, facts=(fact | {"text": text},))
                item = dict(kind="bonus", requirement="具备日语口译能力", jd_quote="日语口译加分",
                            conclusion=conclusion, reason=text, evidence=[{
                                "fact_version_id": fact["fact_version_id"], "relation": relation,
                                "resume_quote": quote, "explanation": "已核对该项经历。",
                            }])
                data = dict(items=[item], questions=[], risks=[], next_steps=[])
                result = validate_analysis(json.dumps(data), current)
                self.assertEqual(result["items"][0]["conclusion"], conclusion)

    def test_shared_modifier_cannot_establish_a_different_skill(self):
        inputs = example(J2)
        fact = inputs.facts[0]
        for skill, unrelated, direct, reason in (
            ("日语口译", "我负责日语笔译。", "我在展会担任日语口译。", "候选人曾担任日语口译。"),
            ("工业机器人调试", "我负责工业机器人销售。", "我负责工业机器人调试。", "已核对相关经历。"),
        ):
            jd = f"{skill}经验优先。"
            pairs = ((unrelated, unrelated), (unrelated, direct), (direct, unrelated), (direct, direct))
            for text, quote in pairs:
                with self.subTest(skill=skill, text=text, quote=quote):
                    current = replace(inputs, job=inputs.job | {"text": jd}, resume_text=quote,
                                      facts=(fact | {"text": text},))
                    item = dict(kind="bonus", requirement=f"能够承担{skill}工作", jd_quote=jd,
                                conclusion="evidenced", reason=reason, evidence=[{
                                    "fact_version_id": fact["fact_version_id"], "relation": "supports",
                                    "resume_quote": quote, "explanation": "已核对原文。",
                                }])
                    response = json.dumps(dict(items=[item], questions=[], risks=[], next_steps=[]))
                    if unrelated in (text, quote):
                        with self.assertRaises(InvalidAnalysis) as caught:
                            validate_analysis(response, current)
                        self.assertEqual(caught.exception.code, "ungrounded_claim")
                    else:
                        self.assertEqual(validate_analysis(response, current)["items"][0], item)
