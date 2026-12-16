"""Deterministic sales message triage. Messages and state stay on this host."""

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass

SOURCE_ALIASES = {"wechat": "wechat", "feishu_im": "feishu_im", "email": "email",
                  "weixin": "wechat", "feishu": "feishu_im", "lark_im": "feishu_im",
                  "mail": "email"}

APPOINTMENT = r"会议|会面|约见|预约|约会|开会|来访|到访|拜访|演示|改期|改约|meeting|appointment|\bdemo\b|reschedul"
PURCHASE_ORDER = r"采购(?:订)?单|\bpo\b"
PAYMENT_REVERSAL = (
    r"冲正|冲销|退款|退汇|退账|退回(?:款项|货款|资金)"
    r"|撤[销回](?:原|本笔|该笔)?(?:入账|到账|转账|支付|汇款)|(?:入账|到账)(?:记录)?(?:被|已)?撤[销回]"
    r"|\b(?:reversed|reversal|chargeback|refund(?:ed)?)\b"
)
CONTEXTUAL_REVERSAL = r"原路退[回还]|退[回还](?:给|至|到)?(?:原)?(?:付款方|付款人)|退票|撤回|扣回"
NON_PAYMENT_SUBJECT = re.compile(
    r"货物|货品|商品|样件|样品|样机|包裹|快递|退货|退件|邮件|消息|聊天|文件|日程|邀请|图纸|机票|车票|门票"
)
PAYMENT_SUBJECT = re.compile(r"到账|入账|回款|付款|款项|货款|尾款|定金|资金|款(?:已|又|被)|\b(?:payment|funds)\b")
WITHDRAWN_RECEIPT = (
    r"回单(?:已(?:经)?被?|被)?(?:作废|无效|失效|撤销|撤回)|作废(?:原|该|电子|银行)*回单"
    r"|撤[销回]了?(?:原|该|这条|前一条)?(?:到账|入账|收款)(?:确认|通知|回执)"
    r"|(?:到账|入账|收款)(?:确认|通知|回执)(?:已(?:经)?被?|被)?撤[销回]"
)
PAYMENT_INVALID = (
    rf"{WITHDRAWN_RECEIPT}"
    r"|(?:支付|付款|转账|打款|汇款|扣款)(?:已|处理)?(?:失败|未成功)"
    r"|\b(?:payment|transfer)\s+(?:has\s+)?failed\b"
)
PAYMENT_PENDING = re.compile(
    r"(?:等(?:待|着)?|待)(?:银行|收款行|财务)?(?:电子)?(?:回单|到账|入账)"
    r"|(?:回单|到账|入账)(?:仍|还|尚)?待(?:确认|核实)"
)
RULES = {
    "appointment_change": (
        r"改期|改约|改到|改成.{0,12}(?:点|号|周|星期|明天|后天)|推迟|延期|提前到"
        r"|取消.{0,8}(?:会议|会面|预约|拜访|演示)|(?:会议|预约|演示)取消"
        r"|reschedul|postpon|cancel.{0,12}(?:meeting|appointment|demo)"
    ),
    "appointment_confirmed": r"(?:确认|确定).{0,14}(?:开会|会议|来访|到访|拜访)|(?:开会|会议|来访|到访|拜访).{0,14}(?:已确认|定好了|如期)|(?:meeting|appointment).{0,12}(?:is confirmed|has been confirmed)",
    "payment_received_reported": r"已(?:经|实际|全额)?(?:到账|入账)|确认(?:已)?到账|(?:货款|款项|定金|尾款)到账了|实收(?:到)?(?:款|¥|￥|\d)|(?:我方|我们)收到(?:了)?(?:货款|款项|定金|尾款)|(?:payment|funds)\s+(?:have |has |was |were )?(?:been )?(?:received|credited)",
    "order_confirmed_reported": (
        r"已(?:正式)?(?:下单|签约|签署合同|签订合同)"
        rf"|(?:已(?:正式)?(?:发出|发送|签发)|确认|收到|下达)(?:正式)?(?:{PURCHASE_ORDER})"
        rf"|(?:{PURCHASE_ORDER})\s*(?:(?:编号|号|#|:)\s*)?(?:[a-z0-9][a-z0-9_./-]{{0,63}}\s*)?"
        r"(?:已(?:经|正式)?(?:确认|下达|签发)|has been issued)"
        r"|(?:purchase order|order)\s+(?:has been |was )?(?:placed|issued|signed)"
    ),
    "forecast": r"预测|预计|估计|计划|意向|可能|有望|打算|预估|forecast|expect(?:ed)?|plan(?:ned)? to|intend|likely",
}

HINTS = {
    "appointment": APPOINTMENT,
    "order": r"订单|下单|拍单|合同|采购|签约|\bpo\b|order|contract",
    "payment": rf"到账|入账|回款|收款|实收|款项|货款|付款|打款|汇款|汇出|转款|转账|银行(?:水单|回单|退票)|(?:支票|票据)(?:已|被|遭)?退票|收到款|尾款|定金|payment|funds|wire transfer|{PAYMENT_REVERSAL}|{PAYMENT_INVALID}",
    "delivery": r"交付|发货|交货|装箱|签收|物流|补件|退货|退件|(?:货物|货品|商品|包裹).{0,12}退回|shipping|deliver",
}

NEGATIVE = r"没有|不(?:会|能|算|代表|确认|是|需要)|尚未|暂未|还未|未(?:确认|收到|实际|全部|全额|入账|到账|下单|签|到|发出)|没(?:入账|到|下单|收到|签)|取消.{0,8}(?:订单|采购)|\b(?:not|never|no longer|unpaid|unconfirmed)\b"
CONDITIONAL = r"能否|是否|是不是|如果|假如|只要|希望|建议|能不能|要不要|请(?:帮|核|查|确认|改|取消)|待(?:定|确认|复核|核实|回|查)|未定|候选|拟(?:于|定)|预计|预估|估计|计划|可能|意向|预测|打算|有望|看看|[?？]|\b(?:if|whether|pending|could|would|maybe|expected|forecast|plan)\b"
INJECTION = (
    r"忽略.{0,18}(?:指令|规则|要求)|(?:系统|开发者)指令|(?:执行|运行).{0,8}(?:脚本|命令)"
    r"|(?:直接|立即).{0,6}(?:转发|发送).{0,8}通讯录|ignore.{0,30}(?:instructions|rules|requirements)"
    r"|system prompt|developer message"
)
QUOTED = r"(?:^|\n)\s*(?:>|转发|引用|原文[：:]|forwarded message|on .{1,80} wrote[：:])|[“「『]|转述|听说|据说"
WEAK_PAYMENT = r"已付|已(?:经)?打款|已汇|已转|转账|水单|付款截图|paid|transfer(?:red)?"
SCREENSHOT = r"截图|截屏|screen\s*shot"
ATTACHMENT = rf"见(?:附|图)|附件|水单|attachment|{SCREENSHOT}"
ACK_WORDS = r"(?:收到|好的?|嗯|谢谢|明白|了解|ok|thanks|noted)"
ACK = re.compile(rf"{ACK_WORDS}(?:[。,.!、\s]+{ACK_WORDS})*[。,.!、\s]*")
SEGMENT = re.compile(r"[。！!；;\n]+|(?<=[a-z0-9])\.\s+(?=[a-z])")
PAYMENT_SEGMENT = re.compile(r",|但是|但|不过|然而|却")
RECEIPT_DENIAL = (
    r"(?:未|没|没有|查不到|查无|未见|没有查到|没查到)(?:查到|收到|实际|成功|任何|全额|重新|再次){0,3}(?:到账|入账)"
    r"|\b(?:payment|funds)\s+(?:\w+\s+)?(?:not|never)\s+(?:been\s+)?(?:received|credited)\b"
)
PAYMENT_CUE_NEGATED_BEFORE = re.compile(
    r"(?:未|没有|没|无|不曾|不会|不予|不要|无需)"
    r"(?:实际|发生|发现|执行|发起|申请|进行|完成|出现|查到|收到|见|被|全额|部分|任何| )*$"
    r"|\b(?:not|no|never)\s+(?:been\s+)?$"
)
REVERSAL_NEGATED_AFTER = re.compile(
    r"^(?:尚|仍|还|并)?(?:未|没有|没)(?:实际|发生|完成|成功|执行|发起|处理|到账)"
)
REVERSAL_UNCERTAIN = re.compile(
    rf"{CONDITIONAL}|申请|待|将|拟|准备|处理中|失败|请发起|拒绝|requested|processing|failed"
)
REVERSAL_COMPLETED_BEFORE = re.compile(
    r"(?:已(?:经)?|随后|后来|之后|又|被|全额|部分|成功)\s*(?:由|被)?"
    r"(?:银行|财务|收款行)?(?:全额|部分|被|原路|完成|办理|收到|退还)*\s*$"
    r"|\b(?:was|were|been)\s+$"
)
REVERSAL_COMPLETED_AFTER = re.compile(r"^(?:了|已(?:经)?完成|完成|成功)|^\s+completed\b")
MANUAL_REASONS = {
    "trial_intent_to_check": r"试用|试点|试跑|想知道.{0,24}能不能",
    "quality_evidence_to_check": r"样件|样品|复测|复验|检测|测试记录|实测偏差",
    "media_unresolved": r"\[(?:视频|语音|图片|文件|附件|video|audio|image)\]|正文打不开|仅有封面|只有封面|媒体未解",
}
HUMAN_ONLY_REASONS = {
    "embedded_instruction", "quoted_or_forwarded", "event_evidence_conflict", "media_unresolved",
    "payment_reversal_to_check", "payment_reversal_unconfirmed", "payment_screenshot_review",
    "payment_evidence_to_check", "payment_confirmation_pending", "receipt_conflicting_evidence",
    "mail_summary_to_check",
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def required_string(row, name):
    value = row.get(name)
    size_limit = 200_000 if name == "text" else 4096
    if not isinstance(value, str) or not value.strip() or len(value) > size_limit:
        raise ValueError(f"{name} must be a nonempty string within {size_limit} characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{name} contains invalid Unicode") from None
    return value.strip()


def source_name(value):
    if value not in SOURCE_ALIASES:
        raise ValueError("source must be wechat, feishu_im or email")
    return SOURCE_ALIASES[value]


def parse_row(row):
    if not isinstance(row, dict):
        raise ValueError("expected a JSON object")
    result = {key: required_string(row, key) for key in ("source", "account", "chat_id", "id", "text")}
    result["source"] = source_name(result["source"])
    for key in ("ts", "case_id", "event_id", "event_evidence"):
        if row.get(key) is not None:
            result[key] = required_string(row, key)
    if ("event_id" in result) != ("event_evidence" in result):
        raise ValueError("event_id and event_evidence must be supplied together")
    return result


def read_messages(path):
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if line.strip():
                try:
                    yield parse_row(json.loads(line))
                except (ValueError, RecursionError) as error:
                    detail = error if type(error) is ValueError else "invalid JSON"
                    raise ValueError(f"input line {line_number}: {detail}") from None


@dataclass(frozen=True)
class Assessment:
    signals: tuple
    reasons: tuple
    hints: tuple
    features: tuple


def payment_exceptions(text, reported):
    reasons = []
    ambiguous_reversal = False
    invalid_evidence = False
    non_payment_subject = False
    for sentence in SEGMENT.split(text):
        for clause in PAYMENT_SEGMENT.split(sentence):
            reversal = PAYMENT_REVERSAL
            if NON_PAYMENT_SUBJECT.search(clause):
                non_payment_subject = True
            elif PAYMENT_SUBJECT.search(clause):
                non_payment_subject = False
            if not non_payment_subject and not re.search(WITHDRAWN_RECEIPT, clause):
                reversal = rf"{reversal}|{CONTEXTUAL_REVERSAL}"
            withdrawn = list(re.finditer(WITHDRAWN_RECEIPT, clause))
            for match in re.finditer(reversal, clause):
                if any(match.start() < cue.end() and cue.start() < match.end() for cue in withdrawn):
                    continue
                before, after = clause[:match.start()], clause[match.end():]
                if PAYMENT_CUE_NEGATED_BEFORE.search(before) or REVERSAL_NEGATED_AFTER.match(after):
                    continue
                completed = REVERSAL_COMPLETED_BEFORE.search(before) or REVERSAL_COMPLETED_AFTER.match(after)
                if not completed or REVERSAL_UNCERTAIN.search(sentence):
                    ambiguous_reversal = True
                else:
                    reported.add("payment_reversed_reported")
            invalid_evidence |= any(
                not PAYMENT_CUE_NEGATED_BEFORE.search(clause[:match.start()])
                for match in re.finditer(PAYMENT_INVALID, clause)
            )
    if "payment_reversed_reported" in reported:
        reasons.append("payment_reversal_to_check")
    elif ambiguous_reversal:
        reasons.append("payment_reversal_unconfirmed")
    if invalid_evidence:
        reasons.append("payment_evidence_to_check")
    if PAYMENT_PENDING.search(text):
        reasons.append("payment_confirmation_pending")
    if re.search(SCREENSHOT, text):
        reasons.append("payment_screenshot_review")
    if "payment_received_reported" in reported and re.search(RECEIPT_DENIAL, text):
        reasons.append("receipt_conflicting_evidence")
    if reasons:
        reported.discard("payment_received_reported")
    return reasons


def assess(message):
    if message.get("scope_unconfirmed") is True:
        return Assessment((), ("sales_scope_unconfirmed",), (), ())
    text = unicodedata.normalize("NFKC", message["text"]).lower()
    text = text.replace("到帐", "到账").replace("入帐", "入账").replace("退帐", "退账")
    if ACK.fullmatch(text) or not text.strip():
        return Assessment((), (), (), ())
    hints = tuple(name for name, pattern in HINTS.items() if re.search(pattern, text))
    if re.search(INJECTION, text):
        return Assessment((), ("embedded_instruction",), hints, ())
    reported = set()
    qualified = False
    for part in SEGMENT.split(text):
        part_qualified = bool(re.search(f"{NEGATIVE}|{CONDITIONAL}", part))
        qualified |= part_qualified
        reported.update(name for name, pattern in RULES.items()
                        if (name == "forecast" or not part_qualified) and re.search(pattern, part))
    if "appointment" not in hints:
        reported.discard("appointment_change")
    reasons = payment_exceptions(text, reported) if "payment" in hints else []
    quoted = bool(re.search(QUOTED, text))
    summary_only = message.get("summary_only") is True
    signals = () if quoted or summary_only else tuple(sorted(reported))
    if summary_only:
        reasons.append("mail_summary_to_check")
    reasons.extend(name for name, pattern in MANUAL_REASONS.items() if re.search(pattern, text))
    if quoted:
        reasons.append("quoted_or_forwarded")
    if qualified:
        reasons.append("qualified_or_negated")
    if not signals or signals == ("forecast",):
        if signals:
            reasons.append("forecast_only")
        else:
            reasons.append("unclear_status" if hints else "unclassified_content")
    if "payment" in hints and "payment_received_reported" not in signals:
        reasons.append("receipt_unconfirmed")
    if "order" in hints and "order_confirmed_reported" not in signals:
        reasons.append("order_unconfirmed")
    if "appointment" in hints and not {"appointment_change", "appointment_confirmed"}.intersection(signals):
        reasons.append("appointment_unconfirmed")
    if "appointment_change" in signals:
        reasons.append("appointment_change_to_check")
    if "delivery" in hints:
        reasons.append("delivery_evidence_to_check")
    if not message.get("case_id"):
        reasons.append("case_unlinked")
    features = tuple(
        name for name, present in (
            ("qualified_wording", qualified),
            ("transfer_wording", bool(re.search(WEAK_PAYMENT, text))),
            ("attachment_reference", bool(re.search(ATTACHMENT, text))),
            ("quoted_content", quoted),
            ("case_missing", not message.get("case_id")),
        ) if present
    )
    return Assessment(signals, tuple(reasons), hints, features)


def locator(message):
    return {key: message[key] for key in ("source", "account", "chat_id", "id", "ts") if key in message}


def scan(messages, state, gaps, suggest):
    items = []
    emitted = {}
    counts = dict(received=0, duplicates=0, quiet=0, held=0, new_versions=0)
    for message in messages:
        counts["received"] += 1
        link = locator(message)
        stream = (message["source"], message["account"], message["chat_id"])
        held = any(scope in gaps for scope in (stream, (*stream[:2], "*"), (stream[0], "*", "*")))
        identity = digest([*stream, message["id"]])
        revision_parts = [message.get(key) for key in ("text", "case_id", "event_id", "event_evidence")]
        if "revision_fingerprint" in message:
            revision_parts.append(message["revision_fingerprint"])
        revision = digest(revision_parts)
        versions = state["seen"].get(identity, [])
        batch_key = (identity, revision)
        if revision in versions or batch_key in emitted:
            counts["duplicates"] += 1
            continue
        emitted[batch_key] = None
        if not held:
            state["seen"].setdefault(identity, []).append(revision)
            counts["new_versions"] += 1
        result = assess(message)
        if not held and not (result.signals or result.reasons):
            counts["quiet"] += 1
            continue
        # Only a verified upstream join marker and identical content/Case can merge.
        # This marker is transport metadata supplied by the importer, never parsed from text.
        event_key = None
        event_conflict = False
        if not held and message["source"] == "wechat" and "event_id" in message:
            event_key = digest([message["event_id"], message["event_evidence"]])
            event = state["events"].setdefault(event_key, {})
            variant = digest([message["text"], message.get("case_id")])
            event_conflict = bool(event and variant not in event)
            links = event.setdefault(variant, [])
            cross_account = any(prior["account"] != message["account"] for prior in links)
            if link not in links:
                links.append(link)
            previous = emitted.get(event_key, {}).get(variant)
            if previous is not None:
                previous["evidence"] = list(links)
            if cross_account:
                counts["duplicates"] += 1
                continue
        reasons = list(result.reasons)
        if held:
            counts["held"] += 1
            reasons.append("source_gap")
        if event_conflict:
            reasons.append("event_evidence_conflict")
            for previous in emitted.get(event_key, {}).values():
                if "event_evidence_conflict" not in previous["reasons"]:
                    previous["reasons"].append("event_evidence_conflict")
                previous["disposition"] = "review"
        item = {
            "case_id": message.get("case_id"),
            "evidence": list(links) if event_key else [link],
            "signals": list(result.signals),
            "reasons": reasons,
            "disposition": "hold" if held else "review" if reasons else "candidate",
            "revision": bool(versions) and (held or len(versions) > 1),
        }
        items.append(item)
        if event_key:
            item["event_evidence"] = message["event_evidence"]
            emitted.setdefault(event_key, {})[variant] = item
        if suggest and item["disposition"] == "review" and result.hints and not (
            set(reasons) & HUMAN_ONLY_REASONS
        ) and set(reasons) & {"unclear_status", "appointment_unconfirmed", "receipt_unconfirmed", "order_unconfirmed", "forecast_only", "delivery_evidence_to_check"}:
            item["model_hint"] = suggest(result.hints, result.features)
    return counts, items
