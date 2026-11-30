"""Tests for verify-replies.py whitespace-insensitive matching + resend-prefix strip.

Two production false misses (2026-11-16):
- one machine, seq 262656 (coverage 0.57): DOM and delivered text differed by
  exactly ONE newline -- DOM has "\\n" after "**7 条为什么推不出去：**", the
  delivered copy does not. After normalize() that is a single-space difference
  inside a 249-char segment with no 。！？；, so the whole segment failed
  substring matching and coverage fell from 1.0 to 0.57.
- one machine, seq 262143 (coverage 0.625): watchdog resend delivery carries the
  standard prefix "上面那条是我自答的，不作数，这是 <M> 的原回复：", which is
  not in the DOM; it merged with the first sentence segment and dragged
  coverage below the 0.75 threshold even though the reply itself is verbatim.

Fix (a): sentence_coverage() compares whitespace-stripped text, so a single
space/newline difference can no longer fail a whole segment.
Fix (b): main() strips the standard resend prefix before the coverage/short
judgement (skip rules run first, unchanged).

All tests are offline: pure-function tests plus main() tests with
fetch_histories monkeypatched and WATCH_FILE/CORRECTED_FILE pointed at
tmp_path. Live state is NEVER touched.
"""
import importlib.util
import json
import os
import sys
import time

import pytest

BRIDGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_verify_replies():
    path = os.path.join(BRIDGE_DIR, "verify-replies.py")
    spec = importlib.util.spec_from_file_location("verify_replies", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


vr = _load_verify_replies()

MACHINES = ["agent-alpha", "agent-beta", "agent-gamma", "agent-delta", "agent-epsilon"]
PREFIX_FMT = "上面那条是我自答的，不作数，这是%s的原回复："

# ---------------------------------------------------------------------------
# Builders reproducing the two false misses
# ---------------------------------------------------------------------------

_LONG_HEAD = "7条为什么推不出去："  # 10 chars
_LONG_FILLER_CHUNK = "现在待发列表里的素材排了很久一直没有推到X上面去"


def _long_segment(with_space):
    """The 249-char punctuation-free segment from seq 262656.

    DOM side has a space after the heading (paragraph break collapsed by
    normalize); the delivered side-chat copy has none. No 。！？； inside,
    so sentence_coverage() treats it as ONE segment.
    """
    body = (_LONG_FILLER_CHUNK * 10)[:249 - len(_LONG_HEAD)]
    seg = _LONG_HEAD + (" " if with_space else "") + body
    assert len(seg.replace(" ", "")) == 249
    assert not any(p in seg for p in "。！？；")
    return seg


# Nine ordinary segments (~38 chars each) that match the DOM exactly.
_SHORT_SEGS = [
    "查到了推池本身没崩8条已经推过去了剩下7条推不出去原因找到了我已经核实过了没有问题",
    "这7条都卡在同一个环节上不是内容问题也不是账号出了问题我已经核实过了没有问题",
    "我把每一条的发送记录都翻了一遍时间戳和返回码全都对上我已经核实过了没有问题",
    "其中有3条是图片链接失效了另外4条是文案里带了敏感词我已经核实过了没有问题",
    "图片那3条我已经重新上传了一遍新的链接都已经生效可用我已经核实过了没有问题",
    "文案那4条我改了几个词重新提交后系统已经放行不再拦截我已经核实过了没有问题",
    "现在7条都已经重新进入待发队列下一轮会自动按顺序发出我已经核实过了没有问题",
    "你可以在面板上看到这7条的状态已经从失败变回了等待发送我已经核实过了没有问题",
    "如果下一轮还有没发出去的我会把具体的报错信息贴出来给你我已经核实过了没有问题",
]


def build_262656():
    """Return (side_text, dom_text) faithful to one machine, seq 262656.

    Ten segments, nine identical, one 249-char segment differing by a
    single space. Pre-fix coverage ~0.57 (miss); post-fix coverage 1.0.
    """
    side_segs = _SHORT_SEGS[:5] + [_long_segment(False)] + _SHORT_SEGS[5:]
    dom_segs = _SHORT_SEGS[:5] + [_long_segment(True)] + _SHORT_SEGS[5:]
    side = "。".join(side_segs) + "。"
    dom = "。".join(dom_segs) + "。"
    return side, dom


MORNING_REPLY = (
    "停了，已验证生效。"
    "ollama和llama-server都停了，11434和14119端口已关，"
    "load从12.45降到9.96，内存释放约11G。"
)


def build_262143(machine="agent-epsilon"):
    """Return (side_text, dom_text) faithful to one machine, seq 262143.

    Side text = standard resend prefix + the real reply verbatim (+ the
    widget token the real message carried, which normalize() strips).
    DOM text = the real reply only.
    """
    side = (PREFIX_FMT % machine) + MORNING_REPLY + "[[hatch_widget:abc123]]"
    return side, MORNING_REPLY


# ---------------------------------------------------------------------------
# Fix (a): whitespace-insensitive sentence coverage
# ---------------------------------------------------------------------------

class TestWhitespaceInsensitiveCoverage:
    def test_misjudgment_262656_single_space_diff(self):
        side, dom = build_262656()
        side_n, dom_n = vr.normalize(side), vr.normalize(dom)
        # The reproduction is real: the long segment differs by one space,
        # so as a raw substring it does NOT occur in the DOM blob.
        long_side = _long_segment(False)
        assert long_side not in dom_n
        assert vr.sentence_coverage(side_n, dom_n) == 1.0

    def test_newlines_and_spaces_ignored(self):
        dom = vr.normalize("第一句很长很长的内容在这里。第二句也很长很长的内容在这里。")
        side = vr.normalize("第一句很长很长的内容在这里。\n\n第二句 也很长很长的内容在这里。")
        assert vr.sentence_coverage(side, dom) == 1.0

    def test_content_change_still_misses(self):
        """One changed character (not whitespace) must still fail: the fix
        must not water the check down."""
        seg_ok = "这一段内容完全一致没有任何改动请放心使用没有问题"
        seg_bad_dom = "这一段内容完全一致没有任何改动请放心使用没有问题"
        seg_bad_side = "这一段内容完全一致没有任何改动请放心使用没有毛病"
        dom = vr.normalize(seg_ok + "。" + seg_bad_dom + "。")
        side = vr.normalize(seg_ok + "。" + seg_bad_side + "。")
        cov = vr.sentence_coverage(side, dom)
        assert cov < vr.COVERAGE_MIN  # 0.5: half the chars fail

    def test_fabricated_message_still_misses(self):
        dom = vr.normalize("推池本身没崩，8条已经推过去了。剩下7条的原因找到了。")
        side = vr.normalize("最近产出素材一切正常，没有发现任何问题。请放心继续使用。")
        assert vr.sentence_coverage(side, dom) == 0.0

    def test_partial_drop_still_verified(self):
        """Documented legitimate case (one machine's reply): the relay's
        copy may drop small bits the DOM keeps; coverage stays >= 0.75.
        The dropped URL pollutes only ONE segment out of five."""
        dom = vr.normalize(
            "榜单在这：https://xbangdan.com/posts/ 今天的前三名都很有意思值得一看。"
            "第二名是一个深夜故事阅读量已经破了百万。"
            "第三名讲的是菜市场里的烟火气评论区都在夸真实。"
            "第四名是一段街头采访路人的回答出乎所有人意料。"
            "第五名是老照片翻拍对比三十年前的街道变化很大。")
        side = vr.normalize(
            "榜单在这：今天的前三名都很有意思值得一看。"
            "第二名是一个深夜故事阅读量已经破了百万。"
            "第三名讲的是菜市场里的烟火气评论区都在夸真实。"
            "第四名是一段街头采访路人的回答出乎所有人意料。"
            "第五名是老照片翻拍对比三十年前的街道变化很大。")
        cov = vr.sentence_coverage(side, dom)
        assert vr.COVERAGE_MIN <= cov < 1.0

    def test_threshold_unchanged(self):
        assert vr.COVERAGE_MIN == 0.75
        assert vr.SENTENCE_MIN == 8


# ---------------------------------------------------------------------------
# Fix (b): resend-prefix strip
# ---------------------------------------------------------------------------

class TestResendPrefixStrip:
    def test_strip_all_machines(self):
        for m in MACHINES:
            text = (PREFIX_FMT % m) + "停了，已验证生效。"
            assert vr.strip_resend_prefix(text, m) == "停了，已验证生效。"

    def test_strip_leaves_plain_text_alone(self):
        assert vr.strip_resend_prefix("停了，已验证生效。", "agent-epsilon") \
            == "停了，已验证生效。"
        # Prefix for a DIFFERENT machine is not stripped (exact match).
        assert vr.strip_resend_prefix(
            (PREFIX_FMT % "agent-epsilon") + "停了，已验证生效。", "agent-alpha") \
            == (PREFIX_FMT % "agent-epsilon") + "停了，已验证生效。"
        # Prefix not at the start is not stripped.
        assert vr.strip_resend_prefix(
            "先说一句：" + (PREFIX_FMT % "agent-epsilon") + "停了。", "agent-epsilon") \
            == "先说一句：" + (PREFIX_FMT % "agent-epsilon") + "停了。"

    def test_misjudgment_262143_prefix_drags_coverage(self):
        side, dom = build_262143()
        side_n, dom_n = vr.normalize(side), vr.normalize(dom)
        # Without the strip the prefix pollutes the first segment: miss.
        assert vr.sentence_coverage(side_n, dom_n) < vr.COVERAGE_MIN
        # With the strip the reply is verbatim: verified.
        stripped = vr.strip_resend_prefix(side_n, "agent-epsilon")
        assert vr.sentence_coverage(stripped, dom_n) == 1.0


# ---------------------------------------------------------------------------
# Skip rules unchanged
# ---------------------------------------------------------------------------

class TestSkipRulesUnchanged:
    def test_transcript_and_correction(self):
        assert vr.is_transcript("以下是 agent-epsilon 最近 20 条对话记录：……")
        assert not vr.is_transcript("以下是别的什么内容")
        assert vr.is_correction("更正：上面那条不是 agent-epsilon 说的。")
        assert not vr.is_correction("上面那条是我自答的，不作数。")

    def test_fixed_acks(self):
        for m in MACHINES:
            assert vr.is_fixed_ack("已转给%s。" % m, m)
            assert not vr.is_fixed_ack("已转给%s。" % m, "agent-alpha"
                                       if m != "agent-alpha" else "agent-beta")
        for ack in ("这次没转过去，系统会补传。", "已点击。", "点击失败。",
                    "已打断。", "打断失败。"):
            assert vr.is_fixed_ack(ack, "agent-gamma")
        # Decorated acks are NOT skipped -- judged against the DOM.
        assert not vr.is_fixed_ack("已转给 agent-epsilon 了。", "agent-epsilon")
        assert not vr.is_fixed_ack("已转给agent-epsilon。顺便说一句", "agent-epsilon")


# ---------------------------------------------------------------------------
# Integration through main() (fetch_histories stubbed, state in tmp_path)
# ---------------------------------------------------------------------------

def _run_main(tmp_path, monkeypatch, machine, side_text, dom_texts, seq=100):
    """Run vr.main() with one side-chat message against stubbed DOM history.
    Returns the parsed stdout JSON."""
    watch_file = os.path.join(str(tmp_path), "reply-watch.json")
    corrected_file = os.path.join(str(tmp_path), "reply-corrected.json")
    input_file = os.path.join(str(tmp_path), "reply-check-input.json")
    now_ms = int(time.time() * 1000)
    with open(input_file, "w", encoding="utf-8") as f:
        json.dump({machine: [{"seq": seq, "text": side_text,
                              "ts": now_ms - 300_000}]}, f, ensure_ascii=False)
    monkeypatch.setattr(vr, "WATCH_FILE", watch_file)
    monkeypatch.setattr(vr, "CORRECTED_FILE", corrected_file)
    monkeypatch.setattr(
        vr, "fetch_histories",
        lambda machines: {machine: [
            {"role": "assistant", "text": "助手消息：" + t} for t in dom_texts]})
    monkeypatch.setattr(sys, "argv",
                        ["verify-replies.py", "--input", input_file])
    assert vr.main() == 0
    with open(watch_file, encoding="utf-8") as f:
        watch = json.load(f)
    return watch


def _run_main_capture(tmp_path, monkeypatch, capsys, *args, **kwargs):
    watch = _run_main(tmp_path, monkeypatch, *args, **kwargs)
    out = json.loads(capsys.readouterr().out)
    return out, watch


class TestMainIntegration:
    def test_main_verifies_262656_whitespace_variant(
            self, tmp_path, monkeypatch, capsys):
        side, dom = build_262656()
        out, watch = _run_main_capture(
            tmp_path, monkeypatch, capsys, "agent-delta", side, [dom])
        assert out["misses"] == []
        assert out["verified"] == [{"machine": "agent-delta", "seq": 100}]
        assert watch["agent-delta"]["last_assistant_seq"] == 100

    def test_main_verifies_262143_prefixed_resend(
            self, tmp_path, monkeypatch, capsys):
        side, dom = build_262143()
        out, watch = _run_main_capture(
            tmp_path, monkeypatch, capsys, "agent-epsilon", side, [dom])
        assert out["misses"] == []
        assert out["verified"] == [{"machine": "agent-epsilon", "seq": 100}]
        assert watch["agent-epsilon"]["last_assistant_seq"] == 100

    def test_main_verifies_short_reply_behind_prefix(
            self, tmp_path, monkeypatch, capsys):
        """Short real reply (<=30 chars after strip) goes through the exact
        short path once the prefix is gone."""
        side = (PREFIX_FMT % "agent-beta") + "停了，已验证生效。"
        out, watch = _run_main_capture(
            tmp_path, monkeypatch, capsys, "agent-beta", side,
            ["停了，已验证生效。"])
        assert out["misses"] == []
        assert out["verified"] == [{"machine": "agent-beta", "seq": 100}]

    def test_main_still_flags_fabricated_reply(
            self, tmp_path, monkeypatch, capsys):
        side = "最近产出素材一切正常，没有发现任何问题。请放心继续使用。"
        dom = "推池本身没崩，8条已经推过去了。剩下7条的原因找到了。"
        out, watch = _run_main_capture(
            tmp_path, monkeypatch, capsys, "agent-gamma", side, [dom])
        assert len(out["misses"]) == 1
        assert out["misses"][0]["seq"] == 100
        assert out["misses"][0]["coverage"] < vr.COVERAGE_MIN
        assert out["verified"] == []
        assert watch["agent-gamma"]["last_assistant_seq"] == 0
