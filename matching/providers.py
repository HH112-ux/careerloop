"""OpenAI-compatible BYO model adapter for M4. No automatic retries or logs."""
import http.client
import json
import re
import socket
import threading
import time
import unicodedata
from contextlib import contextmanager, nullcontext, suppress
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from workspace.probe import model_connection, uses_local_qwen

from . import analysis

MAX_RESPONSE_BYTES = 131072
LOCAL_QWEN_MATCH_RESPONSE_TIMEOUT = 20
LOCAL_QWEN_STREAM_LIMIT = 40
LOCAL_MATCH_INSTRUCTIONS = (
    "每个独立要求和加分点分别占一条，顿号也拆开，按原文顺序逐项覆盖，禁止合并或遗漏。"
    "逐项引用对应的最短原文。每个信息不足项各追问一次，索引为该项在全部 items 中的位置，从零开始。"
    "只输出无空格无换行的紧凑 JSON。要求、理由、说明、问题、原因各用简短一句，尽量在十二字内。"
    "文字不写编号。无额外风险或建议时使用空数组。"
)
LOCAL_MULTI_FACT_INSTRUCTIONS = (
    "\n按原序逐项覆盖要求和加分点，顿号也拆开。jd_quote只摘对应原句。"
    "每项先核对全部facts的对象、动作、否定范围与上下限，先列evidence，再写conclusion和reason。"
    "只引直接相关的事实。resume_quote只选该版本在resume_text中的逐字原文，不能用岗位要求或补答替代，无对应原文填null。"
    "明确否认所需经历或上限低于要求下限时，必须用contradicts引用该反证并判gap，不能判insufficient。"
    "事实互相矛盾用conflict_review。没有使用经历不代表缺乏技能，风险和建议也不得扩大否定。"
    "每个insufficient只问一次真正未知的信息，索引从零起。已答内容不得换场景重问或建议再确认。"
    "版本号只填fact_version_id，索引只填requirement_index。所有文字直接陈述依据，不写编号，数字只照抄材料原文。"
    "每项说明只谈该项，不串用其他条件。出勤理由保留实有上下限与岗位门槛，不能把已知差距说成信息缺失。"
    "否认使用只复述对应事实。只对信息不足项提问，不另添推断。风险和建议如与条目重复，均用空数组。"
    "紧凑JSON，短句。"
)


@sensitive_variables()
def _sentences(text):
    # No comma, colon, semicolon or soft line break: these can introduce the
    # actor, a negation or a limit. Keep punctuation and never join fragments.
    return dict.fromkeys(part.strip() for part in re.split(
        r"(?<=[。！？!?])(?=[^。！？!?])|(?<=\.)\s+", text
    ) if part.strip())


@sensitive_variables()
def _quote_options(facts, resume, authorized):
    # Redaction can join disjoint spans. Match complete units independently
    # in both previews and the bound originals, emitting only preview text.
    original = {f["fact_version_id"]: f["text"] for f in getattr(authorized, "facts", ())}
    common = _sentences(resume).keys() & _sentences(getattr(authorized, "resume_text", "")).keys()
    options = {}
    for fact in facts:
        version = fact["fact_version_id"]
        confirmed = _sentences(original.get(version, ""))
        options[version] = tuple(
            sentence for sentence in _sentences(fact["text"])
            if sentence in common and sentence in confirmed and len(sentence) <= 2000
            and not analysis.contains_private_output(sentence)
        )
    return options


@sensitive_variables()
def _check_quote_options(content, options):
    # A service may disregard the grammar. Reject mismatched pairs without
    # repairing the response. The normal validator still checks every field.
    try:
        report = json.loads(content, object_pairs_hook=analysis._strict_object)
        for item in report["items"]:
            for entry in item["evidence"]:
                version, quote = entry["fact_version_id"], entry["resume_quote"]
                if type(version) is not int or version not in options:
                    raise ProviderError("invalid_fact_reference", "模型引用了本次未选用的事实版本，未保存。")
                if quote is not None and quote not in options[version]:
                    raise ProviderError("invalid_quote", "简历引文与选用的事实版本不符，未保存。")
    except (KeyError, TypeError, ValueError, RecursionError):
        # Preserve the shared validator's handling of malformed reports.
        return


@sensitive_variables()
def _check_conditions(content, schema):
    # Check only the new slot bindings, not the general response schema.
    # A server ignoring prefixItems must not reassign facts or invent advice.
    if "prefixItems" not in schema["properties"]["items"]:
        return

    def matches(value, rule):
        if "enum" in rule:
            return value in rule["enum"]
        if rule.get("type") == "null":
            return value is None
        if "properties" in rule:
            return all(matches(value[k], field) for k, field in rule["properties"].items())
        if rule.get("type") == "array":
            if not isinstance(value, list) or not rule["minItems"] <= len(value) <= rule["maxItems"]:
                return False
            if "prefixItems" in rule:
                return all(matches(v, r) for v, r in zip(value, rule["prefixItems"], strict=True))
            return all(matches(v, rule["items"]) for v in value)
        return True

    try:
        report = json.loads(content, object_pairs_hook=analysis._strict_object)
        if matches(report, schema):
            return
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ProviderError("invalid_response", "模型回复与本次岗位条件或引用约束不符，未应用本次结果。")


@sensitive_variables()
def _simple_conditions(jd):
    # Only specialize lists fully accounted for by the existing JD parser.
    # A heading, compound role, qualifier or unparsed clause keeps the general schema.
    rows = []
    for clause in re.split(r"[。；;，,\n]", jd):
        clause = clause.strip()
        if not clause:
            continue
        label = analysis._REQUIREMENT_LABEL.match(clause)
        if label and label[0].startswith(("负责", "岗位职责")):
            return
        for i, literal in enumerate(clause.split("、")):
            literal = literal.strip()
            part = literal[label.end():] if not i and label else literal
            subject = analysis._BONUS_END.sub("", part).strip()
            if not subject or len(literal) > 120 or analysis.contains_private_output(literal):
                return
            rows.append((subject, literal))
    parsed = list(analysis._explicit_requirements(jd))
    if (2 <= len(rows) <= analysis.MAX_ITEMS and [part for _, part in parsed] == [s for s, _ in rows]
            and len({s.casefold() for s, _ in rows}) == len(rows)):
        return [(kind, s, literal) for (kind, _), (s, literal) in zip(parsed, rows)]


@sensitive_variables()
def _direct_evidence(subject, facts, options, resume):
    # Match a single direct answer only. Never infer a lower bound from an upper
    # bound, a skill level from a denial of use, or consensus from competing facts.
    target = analysis._attendance_bound(subject)
    if target:
        period, unit, low, high = target
        if not re.fullmatch(r"每[周月日天](?:至少|不少于|最多|至多)" + analysis._QUANTITY.pattern, subject):
            return

        def direction(text):
            if not (analysis._ATTENDANCE_PERIOD.search(text) or analysis._QUANTITY.search(text)):
                return "unrelated"
            actual = analysis._attendance_bound(text)
            if not actual or actual[:2] != (period, unit) or not re.fullmatch(
                r"(?:本人|我)?每[周月日天](?:最多|至多|至少|不少于|可以|能|可)?"
                r"(?:实习|出勤|工作|到岗|上班)(?:最多|至多|至少|不少于)?" + analysis._QUANTITY.pattern + r"。?", text
            ) or len(analysis._BOUND.findall(text)) > 1:
                return
            lower, upper = actual[2:]
            if ((low is not None and upper is not None and upper < low)
                    or (high is not None and lower is not None and lower > high)):
                return "contradicts"
            return "supports" if analysis._supports_bound(actual[1:], target[1:]) else "unknown"
    elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_+#.-]*", subject):
        name = re.escape(subject) + r"(?![A-Za-z0-9_+#.-])"

        def direction(text):
            if subject.casefold() not in unicodedata.normalize("NFKC", text).casefold():
                return "unrelated"
            hits = [s for s in _sentences(text) if subject.casefold() in s.casefold()]
            if len(hits) != 1 or analysis._UNCERTAIN.search(text):
                return
            line = hits[0]
            if text == line and analysis._skill_use_denied(subject.casefold(), line) and re.fullmatch(
                r"(?:本人|我)?(?:没有|没|无|从未|未曾|未)\s*(?:(?:使用|用)过?\s*" + name
                + "|" + name + r"\s*的?(?:使用|应用)(?:经历|经验))。?", line, re.I
            ):
                return "contradicts"
            if re.search(r"(?:未|没有|并非|无法|不曾|他人|同事|团队|要求|需要|假设|计划|希望|尝试|若|如能)", text):
                return
            if re.fullmatch(r"(?:本人|我)?(?:曾经|曾)?(?:使用|用)过?\s*" + name
                            + r"(?:\s*(?:完成|制作|编写|开展|进行|实现|处理)[^，,；;。！？\n]*)?。?", line, re.I):
                return "supports"
    else:
        return

    matches = []
    for fact in facts:
        relation = direction(fact["text"])
        if relation is None:
            return
        if relation != "unrelated":
            matches.append((fact["fact_version_id"], relation))
    if len(matches) > 1:
        return
    if not matches or matches[0][1] == "unknown":
        return "insufficient", None, None, ()
    version, relation = matches[0]
    quotes = tuple(q for q in options[version] if direction(q) == relation)
    # A different expression in the resume may be relevant or conflicting.
    # Do not force a classification when literal binding cannot resolve it.
    if any(s not in quotes and direction(s) != "unrelated" for s in _sentences(resume)):
        return
    if relation == "contradicts":
        conclusion = "gap"
    else:
        conclusion = "evidenced" if quotes else "experience_not_expressed"
    return conclusion, version, relation, quotes


@sensitive_variables()
def _match_response_format(job, facts, resume, *, options, direct=False):
    # Count distinct subjects for the general grammar.
    targets = set()
    for kind, part in analysis._explicit_requirements(job["text"]):
        # Mirror _check_coverage's subject normalization so equivalent labels
        # do not force a duplicate item from the model.
        text = " ".join(unicodedata.normalize("NFKC", part).casefold().split())
        subject = re.sub(r"^(?:熟练使用|熟悉|掌握|具备|具有|拥有|有(?=.+经验者?$))", "", text).strip()
        subject = re.sub(r"(?:相关)?(?:经验|能力|技能)者?$", "", subject).strip() or text
        if subject:
            targets.add((kind, subject))
    minimum = len(targets) if 0 < len(targets) <= analysis.MAX_ITEMS else 1

    def obj(**fields):
        return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)

    def array(item, maximum, minimum=0):
        return dict(type="array", items=item, minItems=minimum, maxItems=maximum)

    def enum(values):
        return dict(type="string", enum=list(values))

    string = {"type": "string"}
    label = prose = string
    integer = {"type": "integer"}
    groups = {}
    if len(facts) > 1:
        for version, literals in options.items():
            groups.setdefault(literals, []).append(version)
        # IDs and indices are not sources for numbers. Keep literal quotes
        # untouched and leave numeric material to the normal metric validator.
        sources = [job.get("title", ""), job.get("company", ""), job["text"], resume, *(f["text"] for f in facts)]
        if not any(analysis.NUMERIC_TOKEN.search(unicodedata.normalize("NFKC", s)) for s in sources):
            # Some local grammar compilers insert pattern classes directly
            # between JSON quotes. Keep delimiters and escapes out of prose.
            # Keep subjects and questions long enough for distinct conditions.
            prose = dict(type="string", pattern=r'^[^0-9０-９"\\\x00-\x1f]{1,48}$')
            label = dict(type="string", pattern=r'^[^0-9０-９"\\\x00-\x1f]+$')
            if '"' in job["text"] or '\\' in job["text"]:
                label = dict(type="string", pattern="^[^0-9０-９]+$")

    def citation(ids, relations, literal):
        quote = {"type": "null"}
        if literal:
            quote = {"anyOf": [literal, quote]}
        return obj(fact_version_id=ids, relation=enum(relations),
                   resume_quote=quote, explanation=prose)

    def variant(conclusions, relations, least, most=analysis.MAX_EVIDENCE):
        if groups:
            choices = [
                citation(dict(type="integer", enum=ids), relations, enum(literals) if literals else None)
                for literals, ids in groups.items()
            ]
            evidence = choices[0] if len(choices) == 1 else {"anyOf": choices}
            return obj(kind=enum(analysis.ITEM_KINDS), requirement=label, jd_quote=string,
                       evidence=array(evidence, most, least), conclusion=enum(conclusions), reason=prose)
        evidence = citation(integer, relations, string)
        return obj(kind=enum(analysis.ITEM_KINDS), requirement=string, jd_quote=string,
                   conclusion=enum(conclusions), reason=string, evidence=array(evidence, most, least))

    if len(facts) > 1:
        # The model still selects the conclusion, citations and optional quotes.
        item = {"anyOf": [
            variant(("evidenced", "experience_not_expressed"), ("supports",), 1),
            variant(("gap",), ("contradicts",), 1),
            variant(("insufficient",), analysis.RELATIONS, 0, 0),
            variant(("conflict_review",), ("conflicts", "contradicts"), 2),
        ]}
    else:
        item = variant(analysis.CONCLUSIONS, analysis.RELATIONS, 0)
    question = obj(requirement_index=integer, question=label, why=prose)
    schema = obj(items=array(item, analysis.MAX_ITEMS, minimum),
                 questions=array(question, analysis.MAX_QUESTIONS),
                 risks=array(prose, analysis.MAX_LISTS), next_steps=array(prose, analysis.MAX_LISTS))
    # Compile the entire list or keep the general grammar. In particular a
    # compound duty, unmatched source or competing claim must not disappear.
    rows = _simple_conditions(job["text"]) if groups and direct else None
    if rows and len(rows) == minimum:
        slots, questions, concerns = [], [], []
        for index, (kind, subject, literal) in enumerate(rows):
            answer = _direct_evidence(subject, facts, options, resume)
            if not answer:
                break
            conclusion, version, relation, quotes = answer
            reason = prose
            if version is None:
                evidence = array({}, 0)
                questions.append(obj(requirement_index=dict(type="integer", enum=[index]), question=label, why=prose))
            else:
                explanation = prose
                if relation == "contradicts":
                    # Preserve the scope of an explicit denial, including in
                    # prose. Never turn non-use into a claim about competence.
                    denial = next(f["text"] for f in facts if f["fact_version_id"] == version)
                    if len(denial) > 48 or analysis.contains_private_output(denial):
                        break
                    concerns.append(denial)
                    explanation = enum([denial])
                    if not analysis._attendance_bound(subject):
                        reason = explanation
                ref = obj(fact_version_id=dict(type="integer", enum=[version]), relation=enum([relation]),
                          resume_quote=enum(quotes) if quotes else {"type": "null"}, explanation=explanation)
                evidence = array(ref, 1, 1)
            slots.append(obj(kind=enum([kind]), requirement=enum([subject]), jd_quote=enum([literal]),
                             evidence=evidence, conclusion=enum([conclusion]), reason=reason))
        else:
            def ordered(entries):
                if not entries:
                    return array({}, 0)
                return dict(type="array", prefixItems=entries, minItems=len(entries), maxItems=len(entries))

            # Unknowns already have an actionable question. Restrict optional
            # risk summaries to the direct counterevidence, with no new claims.
            risks = array(enum(concerns), min(len(concerns), analysis.MAX_LISTS)) if concerns else array({}, 0)
            schema = obj(items=ordered(slots), questions=ordered(questions), risks=risks, next_steps=array({}, 0))
    return dict(type="json_schema", json_schema=dict(name="match", strict=True, schema=schema))


class ProviderError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


@contextmanager
def _stream_window(sock):
    # A peer can trickle bytes inside a header or line forever even with a
    # socket timeout. Only content advances the idle deadline, never the cap.
    start = time.monotonic()
    deadline = start + LOCAL_QWEN_MATCH_RESPONSE_TIMEOUT
    done = threading.Event()

    def progress():
        nonlocal deadline
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError
        deadline = min(now + LOCAL_QWEN_MATCH_RESPONSE_TIMEOUT, start + LOCAL_QWEN_STREAM_LIMIT)

    def interrupt():
        while not done.wait(max(0, deadline - time.monotonic())):
            if time.monotonic() >= deadline:
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                break

    guard = threading.Thread(target=interrupt, daemon=True)
    guard.start()
    try:
        yield progress
    finally:
        done.set()
        guard.join()
        if time.monotonic() >= deadline:
            raise TimeoutError


@sensitive_variables()
def _read_chat_stream(response, progress):
    # Ollama emits one data line and a blank line per chat chunk. Bound
    # framing separately from the original content limit (up to 2400 tokens).
    remaining = 1024 * 1024
    content = bytearray()
    stopped = False
    try:
        if response.headers.get_content_type() != "text/event-stream":
            raise ValueError
        while True:
            line = response.readline(remaining + 1)
            separator = response.readline(3) if line.startswith(b"data:") else b""
            remaining -= len(line) + len(separator)
            if remaining < 0 or not line.endswith(b"\n") or separator not in (b"\n", b"\r\n"):
                raise ValueError
            data = line[5:].strip()
            if data == b"[DONE]":
                if not stopped or not content or response.read(1) or response.length:
                    raise ValueError
                return content.decode("utf-8")
            chunk = json.loads(data.decode("utf-8"))
            if stopped or "error" in chunk or chunk["object"] != "chat.completion.chunk":
                raise ValueError
            choice, = chunk["choices"]
            if choice["index"] != 0 or choice["finish_reason"] not in (None, "stop"):
                raise ValueError
            stopped = choice["finish_reason"] == "stop"
            delta = choice["delta"]
            if not isinstance(delta, dict) or not isinstance(delta.get("content", ""), str):
                raise ValueError
            if delta.get("content"):
                content.extend(delta["content"].encode("utf-8"))
                if len(content) > MAX_RESPONSE_BYTES:
                    raise ValueError
                if delta["content"].strip():
                    progress()
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ProviderError("invalid_response", "模型流式响应不完整或格式无效，未应用本次结果。") from None


class OpenAICompatibleProvider:
    name = "openai-compatible"

    def __init__(self, config, *, for_matching=False, for_rewriting=False):
        self.config = config
        self.for_matching = for_matching
        self.for_rewriting = for_rewriting

    @sensitive_variables(
        "messages", "payload", "body", "headers", "key", "preview", "facts", "authorized", "options", "content"
    )
    def complete(self, messages, *, before_request):
        url = urlsplit(self.config.base_url)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        payload = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": 2400,
        }
        if url.hostname in ("localhost", "127.0.0.1", "::1"):
            payload["reasoning_effort"] = "none"
        options = None
        if self.for_matching and uses_local_qwen(self.config):
            payload["temperature"] = 0
            preview = json.loads(messages[1]["content"])
            facts = preview.get("facts", [])
            direct = False
            if len(facts) > 1:
                authorized = before_request()
                # Sanitization may remove qualifiers. A redacted input still
                # uses the four-source quote checks, without forcing relations.
                direct = (getattr(authorized, "job", {}).get("text") == preview["job"]["text"]
                          and getattr(authorized, "resume_text", None) == preview.get("resume_text", "")
                          and {f["fact_version_id"]: f["text"] for f in getattr(authorized, "facts", ())}
                          == {f["fact_version_id"]: f["text"] for f in facts})
                options = _quote_options(facts, preview.get("resume_text", ""), authorized)
            payload["response_format"] = _match_response_format(
                preview["job"], facts, preview.get("resume_text", ""),
                options=options, direct=direct,
            )
            if len(facts) > 1:
                payload["stream"] = True
            system = messages[0]
            instructions = LOCAL_MULTI_FACT_INSTRUCTIONS if len(facts) > 1 else LOCAL_MATCH_INSTRUCTIONS
            payload["messages"] = [
                {**system, "content": system["content"] + instructions}, *messages[1:]
            ]
        elif self.for_rewriting and uses_local_qwen(self.config):
            from rewriting.analysis import local_rewrite_format, local_rewrite_sources_match

            payload["stream"] = True
            preview = json.loads(messages[1]["content"])
            if "matching_focus" in preview:
                payload["response_format"] = local_rewrite_format(preview)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            if self.config.encrypted_key:
                key = Fernet(settings.MODEL_ENCRYPTION_KEY).decrypt(
                    self.config.encrypted_key.encode()
                )
                headers["Authorization"] = "Bearer " + key.decode()
        except (InvalidToken, UnicodeError):
            raise ProviderError(
                "auth_failed",
                "模型密钥无法解密，请重新保存密钥后重试。",
            ) from None

        try:
            if options is None:
                before_request()
            with model_connection(url) as conn:
                # Re-check after DNS/TLS setup, immediately before sending any bytes.
                before_request()
                conn.request("POST", url.path + "/chat/completions", body, headers)
                if payload.get("stream") or (self.for_matching and uses_local_qwen(self.config)):
                    # Connect and send kept their original 12-second timeout.
                    conn.sock.settimeout(LOCAL_QWEN_MATCH_RESPONSE_TIMEOUT)
                with _stream_window(conn.sock) if payload.get("stream") else nullcontext() as progress:
                    response = conn.getresponse()
                    if response.status in (401, 403):
                        raise ProviderError(
                            "auth_failed",
                            "模型鉴权失败，请检查 API Key、模型权限和启用状态。",
                        )
                    if response.status != 200:
                        raise ProviderError(
                            "provider_error",
                            f"模型服务返回 HTTP {response.status}，未应用本次结果。请检查配置后重试。",
                        )
                    if progress:
                        content = _read_chat_stream(response, progress)
                        if self.for_matching:
                            _check_quote_options(content, options)
                            _check_conditions(content, payload["response_format"]["json_schema"]["schema"])
                        elif "response_format" in payload and not local_rewrite_sources_match(content, preview):
                            raise ProviderError("invalid_response", "提案的岗位和事实依据与目标段落不符，未保存。")
                        return content
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
        except ProviderError:
            raise
        except (TimeoutError, OSError, http.client.HTTPException, UnicodeError):
            raise ProviderError(
                "network_failed",
                "模型连接失败或超时，请检查服务状态后重试。",
            ) from None

        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("invalid_response", "模型响应过大，未应用本次结果。")
        try:
            envelope = json.loads(raw.decode("utf-8"))
            content = envelope["choices"][0]["message"]["content"]
        except (UnicodeError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            raise ProviderError(
                "invalid_response",
                "模型响应不符合 OpenAI 对话接口格式，未应用本次结果。请重试。",
            ) from None
        if not isinstance(content, str):
            raise ProviderError(
                "invalid_response",
                "模型响应缺少文本内容，未应用本次结果。请重试。",
            )
        return content


def get_provider(config, *, for_matching=False, for_rewriting=False):
    factory = getattr(settings, "MATCH_PROVIDER_FACTORY", None)
    if factory is not None:
        return factory(config)
    return OpenAICompatibleProvider(config, for_matching=for_matching, for_rewriting=for_rewriting)
