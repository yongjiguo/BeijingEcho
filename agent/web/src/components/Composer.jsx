// 输入栏：自动增高输入框（Enter 发送 / Shift+Enter 换行）+ 语音输入 + 发送按钮 + 键盘提示。
// Step 3：规划进行中（planning）输入框与发送按钮保持可用（走 /api/chat，不打断规划），
// 仅 chat 流自身进行中（busy）时才禁用；planning 时在输入区上方给出明确提示。
// P1：空输入时发送按钮禁用；支持外部 prefill（空状态示例 chip 点击填入）。
// 语音输入（2026-12-26 方案B）：麦克风按钮 → MediaRecorder 录音（上限 30s，再点停止）
// → WebAudio 解码 + 线性插值重采样为 16kHz/16bit/单声道裸 PCM → POST /api/asr
// （后端转发讯飞语音听写）→ 文字追加进输入框。iOS=mp4/aac、Android=webm/opus 都由
// 浏览器自带 decodeAudioData 解码，服务端零格式依赖。录音中点击 = 停止并识别。
import { useEffect, useRef, useState } from "react";
import Icon from "./Icon";

const MAX_H = 100; // 输入框最大高度（约 3 行：72 内容 + 22 padding + 3 border + 余量）
const REC_MAX_MS = 30 * 1000; // 讯飞 iat 单次上限 60s，取 30s 更符合「一句话」场景

// blob（mp4/webm 容器）→ 解码 → 重采样 16k → Int16 PCM buffer
async function blobToPcm16k(blob) {
  const AC = window.AudioContext || window.webkitAudioContext;
  const ctx = new AC();
  let audio;
  try {
    audio = await ctx.decodeAudioData(await blob.arrayBuffer());
  } finally {
    try { ctx.close(); } catch (e) { /* ignore */ }
  }
  const src = audio.getChannelData(0); // 单声道（混缩多声道由浏览器 decode 决定，取第 0 声道足够）
  const ratio = audio.sampleRate / 16000;
  const outLen = Math.max(1, Math.floor(src.length / ratio));
  const pcm = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const i1 = Math.min(i0 + 1, src.length - 1);
    const v = src[i0] + (src[i1] - src[i0]) * (pos - i0); // 线性插值
    pcm[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
  }
  return pcm.buffer;
}

export default function Composer({ onSend, busy, planning, prefill, onPrefillUsed }) {
  const [text, setText] = useState("");
  const [recState, setRecState] = useState("idle"); // idle | rec | busy
  const [micErr, setMicErr] = useState("");
  const ref = useRef(null);
  const recRef = useRef(null);   // { recorder, timer }
  const errTimerRef = useRef(null);

  const grow = () => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    let h = el.scrollHeight;
    // placeholder 折行兜底（2026-12-25 用户反馈：示例文案第二行被裁半）：
    // iOS 等 scrollHeight 不计 placeholder 折行 → 空值时临时借用 placeholder
    // 测量真实所需高度，测完还原（同步操作，React 渲染不会插队）。
    if (!el.value && el.placeholder) {
      const keep = el.value;
      el.value = el.placeholder;
      el.style.height = "auto";
      h = Math.max(h, el.scrollHeight);
      el.value = keep;
      el.style.height = "auto";
    }
    // border-box 补偿：height 含边框而 scrollHeight 不含 → 差出几 px 造成裁切
    const cs = getComputedStyle(el);
    const b = parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth) || 0;
    el.style.height = Math.min(h + b, MAX_H) + "px";
  };

  // 挂载时按 placeholder 实际行数定高（2026-12-25 用户反馈：示例第二行被裁半——
  // 原先 grow 只在输入/prefill 后触发，初始高度停在 rows=1 的单行）。
  useEffect(() => {
    grow();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 卸载时收尾：停止录音/计时器/错误提示计时器，释放麦克风
  useEffect(() => () => {
    if (recRef.current?.recorder && recRef.current.recorder.state !== "inactive") {
      recRef.current.recorder.onstop = null; // 防止卸载后 setState
      recRef.current.recorder.stop();
      recRef.current.recorder.stream?.getTracks().forEach((t) => t.stop());
    }
    if (recRef.current?.timer) clearTimeout(recRef.current.timer);
    if (errTimerRef.current) clearTimeout(errTimerRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 外部 prefill（示例 chip）→ 填入输入框并聚焦到末尾
  useEffect(() => {
    if (!prefill) return;
    setText(prefill);
    if (onPrefillUsed) onPrefillUsed();
    const el = ref.current;
    if (el) {
      el.focus();
      try { el.setSelectionRange(prefill.length, prefill.length); } catch (e) { /* 忽略 */ }
      grow();
    }
  }, [prefill, onPrefillUsed]);

  const value = text.trim();
  const canSend = value.length > 0 && !busy; // P1：空输入禁用发送

  const submit = () => {
    if (!canSend) return;
    setText("");
    onSend(value);
    requestAnimationFrame(grow);
  };

  const showMicErr = (msg) => {
    setMicErr(msg);
    clearTimeout(errTimerRef.current);
    errTimerRef.current = setTimeout(() => setMicErr(""), 3200);
  };

  const toggleMic = () => {
    // 录音中再点 = 停止并识别；空闲则开始录音
    if (recState === "rec") {
      recRef.current?.recorder?.stop();
      return;
    }
    if (recState !== "idle") return;
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      showMicErr("当前浏览器不支持语音输入");
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then((stream) => {
      const recorder = new MediaRecorder(stream);
      const chunks = [];
      recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        if (recRef.current?.timer) clearTimeout(recRef.current.timer);
        setRecState("busy");
        try {
          const blob = new Blob(chunks);
          if (blob.size < 800) throw new Error("录音太短");
          const pcm = await blobToPcm16k(blob);
          const resp = await fetch("/api/asr", {
            method: "POST",
            headers: { "Content-Type": "application/octet-stream" },
            body: pcm,
          });
          const data = await resp.json().catch(() => ({}));
          if (!resp.ok) throw new Error(String(data.detail || "识别失败").replace(/^语音识别失败：/, ""));
          const said = (data.text || "").trim();
          if (!said) { showMicErr("没听清，请再试一次"); return; }
          setText((prev) => {
            const next = prev ? prev + said : said; // 追加，保留已输入内容
            requestAnimationFrame(grow);
            return next;
          });
          ref.current?.focus();
        } catch (err) {
          showMicErr(String(err.message || err).slice(0, 80));
        } finally {
          setRecState("idle");
          recRef.current = null;
        }
      };
      recRef.current = { recorder };
      recorder.start();
      setRecState("rec");
      // 上限 30s 自动停止并识别（recorder.onstop 统一收尾）
      recRef.current.timer = setTimeout(() => {
        if (recorder.state !== "inactive") recorder.stop();
      }, REC_MAX_MS);
    }).catch((err) => {
      showMicErr(err.name === "NotAllowedError"
        ? "麦克风权限被拒绝，请在浏览器设置中允许后重试"
        : "无法访问麦克风");
    });
  };

  return (
    <footer className="inputbar">
      {planning && <div className="plan-hint">正在生成行程，你可以继续补充需求</div>}
      {micErr && <div className="mic-err">{micErr}</div>}
      <div className="inputbar-inner">
        <button
          id="mic-btn"
          className={"mic-btn" + (recState === "rec" ? " rec" : "")}
          disabled={recState === "busy"}
          title={recState === "rec" ? "停止并识别" : "语音输入"}
          aria-label="语音输入"
          onClick={toggleMic}
        >
          <Icon name="mic" size={18} />
        </button>
        <textarea
          id="chat-input"
          ref={ref}
          rows={1}
          autoComplete="off"
          autoFocus
          placeholder={recState === "rec" ? "正在录音…说完点一下麦克风" : "例如：12月26号从成都去北京玩两天，两个人"}
          value={text}
          onChange={(e) => { setText(e.target.value); grow(); }}
          onBlur={() => {
            // 失焦复位（2026-12-25）：iOS（含 iOS Chrome/WKWebView）聚焦小字号输入框
            // 引发的页面缩放在失焦后不自动复位。本页滚动在 .app-main 内、window 不滚，
            // scrollTo 无效——改用「瞬态 maximum-scale=1 重设 viewport meta」触发
            // 视觉视口缩放归位，120ms 后还原 meta（恢复双指缩放能力）。
            try {
              const vp = document.querySelector('meta[name="viewport"]');
              if (!vp) return;
              const base = "width=device-width, initial-scale=1";
              window.setTimeout(() => {
                vp.setAttribute("content", base + ",maximum-scale=1");
                window.setTimeout(() => vp.setAttribute("content", base), 120);
              }, 0);
            } catch (e) { /* ignore */ }
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
          }}
        />
        <button id="send-btn" disabled={!canSend} onClick={submit} title="发送">
          {busy ? "发送中…" : recState === "busy" ? "识别中…" : "发送"}
        </button>
      </div>
      <div className="inputbar-hint">Enter 发送 · Shift+Enter 换行</div>
    </footer>
  );
}
