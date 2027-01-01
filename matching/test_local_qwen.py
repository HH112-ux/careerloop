"""Offline local request and citation checks."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from workspace.discovery import intent
from workspace.models import ModelConfig
from workspace.probe import uses_local_qwen

from .providers import ProviderError, _check_quote_options, _quote_options, get_provider


class LocalQwenTests(SimpleTestCase):
    def setUp(self):
        self.config = ModelConfig(base_url="http://127.0.0.1:11434/v1", model="qwen3.5:9b-mlx")

    def intent_request(self):
        form = intent.Description({"description": "希望在北京从事设计工作", "consent": True})
        self.assertTrue(form.is_valid())
        with patch.object(intent, "authorize", return_value=self.config), \
                patch.object(intent, "model_connection") as connect:
            send = connect.return_value.__enter__.return_value.request
            send.side_effect = TimeoutError
            self.assertIsNone(intent.parse(None, form, ""))
            send.assert_called_once()
            payload = json.loads(send.call_args.args[2])
        self.assertEqual(payload["messages"][1]["content"], form.cleaned_data["description"])
        return payload

    def test_intent_schema_matches_form_and_keeps_validation(self):
        payload = self.intent_request()
        self.assertEqual(payload["temperature"], 0)
        self.assertEqual(payload["max_tokens"], 500)
        response_format = payload["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        self.assertTrue(response_format["json_schema"]["strict"])
        schema = response_format["json_schema"]["schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], list(intent.Conditions.base_fields))
        self.assertEqual(set(schema["properties"]), set(intent.Conditions.base_fields))
        self.assertEqual(schema["properties"]["remote"]["enum"], ["", "yes"])
        fields = dict.fromkeys(intent.Conditions.base_fields, "")
        for extra in ({"remote": "prefer"}, {"salary_currency_level": "prefer"}):
            with self.assertRaises(ValueError):
                intent.validate(fields | extra)

    def provider_request(self, jd="团队简介", facts=(), resume="", *, original=None, **options):
        content = json.dumps({"job": {"text": jd}, "facts": facts, "resume_text": resume}, ensure_ascii=False)
        messages = [{"role": "system", "content": "原指令"}, {"role": "user", "content": content}]
        with patch("matching.providers.model_connection") as connect:
            send = connect.return_value.__enter__.return_value.request
            send.side_effect = TimeoutError
            with self.assertRaises(ProviderError) as caught:
                get_provider(self.config, **options).complete(
                    messages, before_request=lambda: SimpleNamespace(
                        resume_text=resume if original is None else original, facts=facts, job={"text": jd}
                    )
                )
            self.assertEqual(caught.exception.code, "network_failed")
            send.assert_called_once()
            payload = json.loads(send.call_args.args[2])
        self.assertEqual(messages[0]["content"], "原指令")
        self.assertEqual(messages[1]["content"], content)
        self.assertEqual(payload["messages"][1:], messages[1:])
        self.assertEqual(payload["max_tokens"], 2400)
        return payload

    def test_only_matching_gets_extra_instructions_on_shared_provider(self):
        rewrite = self.provider_request()
        self.assertNotIn("temperature", rewrite)
        self.assertNotIn("response_format", rewrite)
        self.assertEqual(rewrite["messages"][0]["content"], "原指令")
        match = self.provider_request(for_matching=True)
        self.assertEqual(match["temperature"], 0)
        self.assertIn("逐项覆盖", match["messages"][0]["content"])

    def test_schema_only_counts_distinct_explicit_conditions(self):
        for jd, expected in (
            ("要求摄影；剪辑加分。", 2),
            ("加分项：绘画、书法。要求摄影。要求摄影。", 3),
            ("要求具有摄影经验；要求摄影。", 1),
            ("团队使用绘画、书法。", 1),
        ):
            with self.subTest(jd=jd):
                request = self.provider_request(jd, for_matching=True)
                spec = request["response_format"]["json_schema"]
                self.assertTrue(spec["strict"])
                self.assertEqual(spec["schema"]["properties"]["items"]["minItems"], expected)
                for text in ("摄影", "剪辑", "绘画", "书法"):
                    self.assertNotIn(text, json.dumps(spec, ensure_ascii=False))
                    self.assertNotIn(text, request["messages"][0]["content"])

    def test_multiple_facts_bind_conclusions_to_selected_evidence_only_for_matching(self):
        facts = [{"fact_version_id": n, "text": "合成事实"} for n in (17, 29)]
        match = self.provider_request("要求设计；排版加分。", facts, for_matching=True)
        spec = match["response_format"]["json_schema"]["schema"]["properties"]
        self.assertEqual(spec["items"]["minItems"], 2)
        self.assertGreater(spec["questions"]["maxItems"], 0)
        self.assertNotIn("合成事实", json.dumps(spec, ensure_ascii=False))
        rules = {}
        for branch in spec["items"]["items"]["anyOf"]:
            fields = branch["properties"]
            evidence = fields["evidence"]
            citation = evidence["items"]["properties"]
            self.assertEqual(citation["fact_version_id"]["enum"], [17, 29])
            for conclusion in fields["conclusion"]["enum"]:
                rules[conclusion] = (evidence["minItems"], evidence["maxItems"], citation["relation"]["enum"])
        self.assertEqual(rules, {
            "evidenced": (1, 8, ["supports"]), "experience_not_expressed": (1, 8, ["supports"]),
            "gap": (1, 8, ["contradicts"]), "insufficient": (0, 0, ["supports", "contradicts", "conflicts"]),
            "conflict_review": (2, 8, ["conflicts", "contradicts"]),
        })
        for selected in ([], facts[:1]):
            original = self.provider_request(facts=selected, for_matching=True)
            item = original["response_format"]["json_schema"]["schema"]["properties"]["items"]["items"]
            self.assertNotIn("anyOf", item)
        self.assertNotIn("response_format", self.provider_request(facts=facts))

    def test_multi_fact_metadata_is_not_a_source_of_numbers(self):
        facts = [{"fact_version_id": 17, "text": "每周最多到岗两天"},
                 {"fact_version_id": 29, "text": "没有排版经历"}]
        request = self.provider_request("要求每周至少三天；排版加分。", facts, for_matching=True)
        fields = request["response_format"]["json_schema"]["schema"]["properties"]
        prose = [fields[name]["items"] for name in ("risks", "next_steps")]
        ask = fields["questions"]["items"]["properties"]
        self.assertEqual(ask["requirement_index"], {"type": "integer"})
        prose.extend([ask["question"], ask["why"]])
        for branch in fields["items"]["items"]["anyOf"]:
            item = branch["properties"]
            self.assertLess(list(item).index("evidence"), list(item).index("conclusion"))
            self.assertEqual(item["jd_quote"], {"type": "string"})
            citation = item["evidence"]["items"]["properties"]
            self.assertEqual(citation["fact_version_id"]["enum"], [17, 29])
            prose.extend([item["reason"], item["requirement"], citation["explanation"]])
        for field in prose:
            self.assertRegex("每周最多到岗两天", field["pattern"])
            self.assertNotRegex("事实 17", field["pattern"])
            self.assertNotRegex("版本２９", field["pattern"])
        for text in ("排版", "两天", "三天"):
            self.assertNotIn(text, request["messages"][0]["content"])
            self.assertNotIn(text, json.dumps(fields, ensure_ascii=False))

    def test_multi_fact_prose_stops_at_json_boundaries_without_shortening_quotes_or_questions(self):
        facts = [{"fact_version_id": n, "text": "活动策划"} for n in (17, 29)]
        subject = "策划" * 30
        payload = self.provider_request("要求" + subject, facts, for_matching=True)
        spec = payload["response_format"]["json_schema"]["schema"]["properties"]
        item = spec["items"]["items"]["anyOf"][0]["properties"]
        citation = item["evidence"]["items"]["properties"]
        self.assertEqual(item["jd_quote"], {"type": "string"})
        self.assertEqual(citation["resume_quote"], {"type": "null"})
        ask = spec["questions"]["items"]["properties"]
        self.assertRegex(subject, item["requirement"]["pattern"])
        self.assertRegex(subject + "吗？", ask["question"]["pattern"])
        for field in (item["reason"], citation["explanation"], ask["why"],
                      spec["risks"]["items"], spec["next_steps"]["items"]):
            self.assertRegex("甲" * 48, field["pattern"])
            for invalid in ("甲" * 49, '甲","乙', "甲" + chr(92) + "乙", "甲" + chr(10) + "乙"):
                self.assertNotRegex(invalid, field["pattern"])
        for escaped in ('活动"策划"', "活动" + chr(92) + "策划"):
            payload = self.provider_request("要求" + escaped, facts, for_matching=True)
            spec = payload["response_format"]["json_schema"]["schema"]["properties"]
            item = spec["items"]["items"]["anyOf"][0]["properties"]
            self.assertRegex(escaped, item["requirement"]["pattern"])

    def test_numeric_source_or_single_fact_keeps_unrestricted_prose(self):
        facts = [{"fact_version_id": n, "text": "活动策划"} for n in (17, 29)]
        for jd, selected, resume in (("至少3天", facts, ""), ("策划", facts, "策划２次活动"),
                                     ("策划", [facts[0], facts[1] | {"text": "策划5次活动"}], ""),
                                     ("策划", facts[:1], "")):
            request = self.provider_request(jd, selected, resume, for_matching=True)
            self.assertNotIn('"pattern"', json.dumps(request["response_format"]))

    def test_gap_quote_is_optional_only_for_facts_in_previewed_resume(self):
        facts = [{"fact_version_id": 17, "text": "仅参加过校内展览。"},
                 {"fact_version_id": 29, "text": "未参加过校外展览。"}]
        for resume, expected in (("", set()), (facts[0]["text"], {17}),
                                 (facts[1]["text"], {29}), ("".join(f["text"] for f in facts), {17, 29})):
            with self.subTest(resume=resume):
                request = self.provider_request("要求参展经历。", facts, resume, for_matching=True)
                spec = request["response_format"]["json_schema"]["schema"]
                items = spec["properties"]["items"]["items"]["anyOf"]
                gap = next(b for b in items if b["properties"]["conclusion"]["enum"] == ["gap"])
                entry = gap["properties"]["evidence"]["items"]
                seen = set()
                for option in entry.get("anyOf", [entry]):
                    fields = option["properties"]
                    self.assertEqual(fields["relation"]["enum"], ["contradicts"])
                    for version in fields["fact_version_id"]["enum"]:
                        self.assertNotIn(version, seen)
                        seen.add(version)
                        quote = fields["resume_quote"]
                        types = {q["type"] for q in quote.get("anyOf", [quote])}
                        self.assertEqual(types, {"null", "string"} if version in expected else {"null"})
                self.assertEqual(seen, {17, 29})
                for fact in facts:
                    self.assertEqual(fact["text"] in json.dumps(spec, ensure_ascii=False),
                                     fact["fact_version_id"] in expected)
                self.assertNotIn("展览", request["messages"][0]["content"])

    def test_each_quote_is_bound_to_the_selected_version_and_both_resume_texts(self):
        first, other, joined = '整理"简报"。', "制作展板。", "活动 复盘"
        facts = [dict(fact_version_id=n, text=text) for n, text in (
            (37, first), (12, other), (91, first), (14, "仅有补答"), (18, joined), (19, "岗位原句"),
        )]
        resume = chr(10).join([first, other, joined])
        request = self.provider_request("岗位原句", facts, resume, for_matching=True,
                                        original=resume.replace(joined, "活动 hidden@example.invalid 复盘"))
        self.assertNotIn("hidden@", json.dumps(request))
        spec = request["response_format"]["json_schema"]["schema"]
        for branch in spec["properties"]["items"]["items"]["anyOf"]:
            fields = branch["properties"]
            self.assertEqual(fields["jd_quote"], {"type": "string"})
            if not fields["evidence"]["maxItems"]:
                continue
            seen = {}
            for option in fields["evidence"]["items"]["anyOf"]:
                entry = option["properties"]
                for version in entry["fact_version_id"]["enum"]:
                    self.assertNotIn(version, seen)
                    seen[version] = entry["resume_quote"]
            self.assertEqual(set(seen), {37, 12, 91, 14, 18, 19})
            for version, text in ((37, first), (12, other), (91, first)):
                self.assertEqual(seen[version], {"anyOf": [{"type": "string", "enum": [text]}, {"type": "null"}]})
            for version in (14, 18, 19):
                self.assertEqual(seen[version], {"type": "null"})

    def test_whole_sentences_anywhere_in_each_bound_version(self):
        first, second, extra = "整理采访资料。", "核对了三份清单。", "另存档。"
        facts = [dict(fact_version_id=17, text=extra + first + second + first),
                 dict(fact_version_id=29, text=extra + second)]
        resume = second + first
        payload = self.provider_request(facts=facts, resume=resume, for_matching=True)
        schema = payload["response_format"]["json_schema"]["schema"]
        expected = {17: (first, second), 29: (second,)}
        for variant in schema["properties"]["items"]["items"]["anyOf"]:
            choices = variant["properties"]["evidence"]["items"]["anyOf"]
            options = {}
            for choice in choices:
                entry = choice["properties"]
                literal, empty = entry["resume_quote"]["anyOf"]
                self.assertEqual(empty, {"type": "null"})
                for version in entry["fact_version_id"]["enum"]:
                    options[version] = tuple(literal["enum"])
            self.assertEqual(options, expected)
        for version, quotes in expected.items():
            for quote in (first, second, first + second, first[:-1], extra):
                raw = json.dumps({"items": [{"evidence": [{"fact_version_id": version, "resume_quote": quote}]}]})
                if quote in quotes:
                    _check_quote_options(raw, expected)
                else:
                    with self.assertRaises(ProviderError):
                        _check_quote_options(raw, expected)

    def test_sentence_boundaries_keep_denial_actor_and_limits_in_all_sources(self):
        sentence = "主持展览。"
        for prefix in ("没有", "由同事", "仅协助，主管", "职责是记录；由同事", "尚未\n", "最多每月一次，负责"):
            for source in range(4):
                texts = [sentence] * 4
                texts[source] = prefix + sentence
                bound = SimpleNamespace(resume_text=texts[0], facts=[dict(fact_version_id=7, text=texts[1])])
                self.assertEqual(_quote_options([dict(fact_version_id=7, text=texts[2])], texts[3], bound), {7: ()})
        text = "每周最多到岗三天。未负责对外联络。"
        facts = [dict(fact_version_id=23, text=text)]
        bound = SimpleNamespace(resume_text=text, facts=facts)
        self.assertEqual(_quote_options(facts, text, bound), {23: ("每周最多到岗三天。", "未负责对外联络。")})

        for incomplete in (None, SimpleNamespace(resume_text=text), SimpleNamespace(facts=facts)):
            self.assertEqual(_quote_options(facts, text, incomplete), {23: ()})

    def test_mismatched_literal_is_rejected_even_when_the_service_ignores_the_schema(self):
        options = {12: ("组织校内展览。",), 17: ()}
        for version, quote, error in (
            (12, options[12][0], None), (17, None, None), (12, None, None),
            (17, options[12][0], "invalid_quote"), (12, "组织校内展览", "invalid_quote"),
            (99, None, "invalid_fact_reference"), (12.0, options[12][0], "invalid_fact_reference"),
        ):
            ref = {"fact_version_id": version, "resume_quote": quote}
            raw = json.dumps({"items": [{"evidence": []}, {"evidence": [ref]}]})
            with self.subTest(version=version, quote=quote):
                if error:
                    with self.assertRaises(ProviderError) as caught:
                        _check_quote_options(raw, options)
                    self.assertEqual(caught.exception.code, error)
                else:
                    _check_quote_options(raw, options)

    def test_unverified_endpoints_and_models_keep_existing_requests(self):
        self.config.encrypted_key = "present"
        self.assertFalse(uses_local_qwen(self.config))
        self.config.encrypted_key = ""
        for url, model in (
            (self.config.base_url, "another-model"),
            ("http://127.0.0.1:8888/v1", self.config.model),
            ("http://127.0.0.1:11434/other", self.config.model),
            ("https://example.invalid/v1", self.config.model),
        ):
            with self.subTest(url=url, model=model):
                self.config.base_url, self.config.model = url, model
                draft = self.intent_request()
                match = self.provider_request(for_matching=True)
                for payload in (draft, match):
                    self.assertNotIn("temperature", payload)
                    self.assertNotIn("response_format", payload)
                    self.assertEqual("reasoning_effort" in payload, url.startswith("http://"))
                self.assertEqual(draft["messages"][0]["content"], intent.PROMPT)
                self.assertEqual(match["messages"][0]["content"], "原指令")

    def test_separate_bound_conditions_are_derived_from_inputs(self):
        facts = [dict(fact_version_id=73, text="每月最多到岗七天"),
                 dict(fact_version_id=49, text="从未用过 Rust。"),
                 dict(fact_version_id=11, text="另有记录。使用 Ruby 制作报表。")]
        jd = "Rust 加分；要求每月至少八天、Ruby。"

        def plan(selected, body="使用 Ruby 制作报表。"):
            request = self.provider_request(jd, selected, body, for_matching=True)
            return request["response_format"]["json_schema"]["schema"]["properties"]

        fields = plan(facts)
        self.assertEqual(fields, plan(facts[::-1]))
        self.assertEqual(fields["questions"]["maxItems"], 0)
        for slot, subject, version, relation, conclusion in zip(
            fields["items"]["prefixItems"], ("Rust", "每月至少八天", "Ruby"), (49, 73, 11),
            ("contradicts", "contradicts", "supports"), ("gap", "gap", "evidenced"), strict=True,
        ):
            row = slot["properties"]
            self.assertEqual(row["requirement"]["enum"], [subject])
            self.assertEqual(row["conclusion"]["enum"], [conclusion])
            ref = row["evidence"]["items"]["properties"]
            self.assertEqual(ref["fact_version_id"]["enum"], [version])
            self.assertEqual(ref["relation"]["enum"], [relation])
        self.assertEqual(ref["resume_quote"]["enum"], ["使用 Ruby 制作报表。"])
        self.assertEqual(fields["items"]["prefixItems"][0]["properties"]["reason"]["enum"], [facts[1]["text"]])
        for actual, expected in (("每月至少到岗九天", "experience_not_expressed"),
                                 ("每月最多到岗九天", "insufficient"), ("仅限上午", "insufficient")):
            result = plan([facts[0] | {"text": actual}, *facts[1:]])
            row = result["items"]["prefixItems"][1]["properties"]
            self.assertEqual(row["conclusion"]["enum"], [expected])
            if expected == "insufficient":
                self.assertEqual(row["evidence"]["maxItems"], 0)
                question, = result["questions"]["prefixItems"]
                self.assertEqual(question["properties"]["requirement_index"]["enum"], [1])
        result = plan(facts[1:2] + [facts[0]])
        question, = result["questions"]["prefixItems"]
        self.assertEqual(question["properties"]["requirement_index"]["enum"], [2])
        for extra in ("使用 Rust 完成作业。", "同事使用 Ruby 完成任务。", "每周可到岗三天"):
            self.assertNotIn("prefixItems", plan(facts + [dict(fact_version_id=91, text=extra)])["items"])

    def test_partial_or_conflicting_inputs_keep_general_schema(self):
        facts = [dict(fact_version_id=16, text="没有 Go 使用经历"), dict(fact_version_id=41, text="使用 Rust。")]
        for jd, resume, original in (("要求 Go、Rust。另有值班职责。", "", ""),
                                     ("要求 Go、Rust。", "使用 Go。", "使用 Go。"),
                                     ("要求 Go、Rust。", "使用 Rust。", "使用 hidden@example.invalid Rust。")):
            request = self.provider_request(jd, facts, resume, original=original, for_matching=True)
            self.assertNotIn("prefixItems", request["response_format"]["json_schema"]["schema"]["properties"]["items"])

    def test_returned_conditions_remain_bound_even_if_server_ignores_schema(self):
        from .providers import _check_conditions

        facts = [dict(fact_version_id=31, text="每周最多到岗两天"), dict(fact_version_id=17, text="使用 Rust。")]
        request = self.provider_request("要求每周至少三天、Rust。", facts, for_matching=True)
        schema = request["response_format"]["json_schema"]["schema"]
        report = dict(items=[
            dict(kind="hard", requirement="每周至少三天", jd_quote="要求每周至少三天", conclusion="gap",
                 reason="最多两天，未达到要求", evidence=[dict(fact_version_id=31, relation="contradicts",
                                                    resume_quote=None, explanation=facts[0]["text"])]),
            dict(kind="hard", requirement="Rust", jd_quote="Rust", conclusion="experience_not_expressed",
                 reason="有过使用经历", evidence=[dict(fact_version_id=17, relation="supports",
                                                resume_quote=None, explanation="本人确认使用过")]),
        ], questions=[], risks=[], next_steps=[])
        self.assertIn("prefixItems", schema["properties"]["items"])
        _check_conditions(json.dumps(report), schema)
        for bad in (dict(items=report["items"][::-1]), dict(questions=[{}]), dict(next_steps=["再问出勤"]),
                    dict(risks=["已满足出勤要求"])):
            with self.assertRaises(ProviderError):
                _check_conditions(json.dumps(report | bad), schema)
        report["items"][0]["evidence"][0]["relation"] = "supports"
        with self.assertRaises(ProviderError):
            _check_conditions(json.dumps(report), schema)
