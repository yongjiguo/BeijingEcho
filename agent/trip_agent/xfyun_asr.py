# -*- coding: utf-8 -*-
"""讯飞语音听写（流式版 iat v2）客户端：后端侧封装。

链路（2026-12-26 语音输入功能）：前端 MediaRecorder 录音 → WebAudio 解码并
重采样为 16kHz/16bit/单声道裸 PCM → POST /api/asr（application/octet-stream）
→ 本模块连 wss://iat-api.xfyun.cn/v2/iat，按「首帧 status=0(business 配置)
+ 中帧 status=1 + 尾帧 status=2」协议推流 → 拼接 result.ws[*].cw[*].w 返回文本。

凭证：环境变量 XFYUN_API_KEY / XFYUN_API_SECRET（iat v2 签名只用这两项，
XFYUN_APPID 仅账号归属，留作兼容）。配置在 /opt/trip-agent/.env。

推帧节奏：官方建议每帧 1280 字节（40ms）间隔——30 秒录音要 30 秒推完太慢；
取 10ms 间隔（业界常用加速值，实测兼容），30s 音频约 7.5s 推完 + 识别耗时。
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlencode

import websockets

IAT_HOST = "iat-api.xfyun.cn"
IAT_PATH = "/v2/iat"
# 讯飞 iat 单次最长 60s；16k*16bit 单声道 = 32KB/s → 60s≈1.9MB，上限 4MB 防异常超大请求
MAX_AUDIO_BYTES = 4 * 1024 * 1024
FRAME_BYTES = 1280     # 官方建议帧大小（40ms @ 16k/16bit/mono）
FRAME_INTERVAL = 0.01  # 推帧间隔（秒）：10ms 加速档


class ASRError(Exception):
    """语音识别失败（配置缺失 / 音频非法 / 讯飞返回错误）。"""


def _auth_url() -> str:
    """按讯飞 WebAPI 规范生成带 HMAC-SHA256 签名的 wss 地址。"""
    api_key = os.environ.get("XFYUN_API_KEY", "")
    api_secret = os.environ.get("XFYUN_API_SECRET", "")
    if not api_key or not api_secret:
        raise ASRError("缺少讯飞凭证：XFYUN_API_KEY / XFYUN_API_SECRET 未配置")
    date = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())
    origin = f"host: {IAT_HOST}\ndate: {date}\nGET {IAT_PATH} HTTP/1.1"
    sig = base64.b64encode(
        hmac.new(api_secret.encode(), origin.encode(), hashlib.sha256).digest()
    ).decode()
    auth_origin = (
        f'api_key="{api_key}", algorithm="hmac-sha256", '
        f'headers="host date request-line", signature="{sig}"'
    )
    authorization = base64.b64encode(auth_origin.encode()).decode()
    q = urlencode({"authorization": authorization, "date": date, "host": IAT_HOST})
    return f"wss://{IAT_HOST}{IAT_PATH}?{q}"


async def recognize(pcm: bytes, timeout: float = 15.0) -> str:
    """16kHz/16bit/单声道裸 PCM → 中文文本（strip 后可能为空=未识别出内容）。"""
    if not pcm:
        raise ASRError("音频为空")
    if len(pcm) > MAX_AUDIO_BYTES:
        raise ASRError("音频超长（单次上限约 60 秒）")

    chunks = [pcm[i:i + FRAME_BYTES] for i in range(0, len(pcm), FRAME_BYTES)]
    url = _auth_url()

    async with websockets.connect(url, open_timeout=timeout) as ws:

        async def push_frames():
            for idx, chunk in enumerate(chunks):
                frame = {
                    "data": {
                        "status": 0 if idx == 0 else (2 if idx == len(chunks) - 1 else 1),
                        "format": "audio/L16;rate=16000",
                        "encoding": "raw",
                        "audio": base64.b64encode(chunk).decode(),
                    },
                }
                if idx == 0:
                    # common.app_id 必传（缺失/错名报 10313 或 10163）
                    frame["common"] = {"app_id": os.environ.get("XFYUN_APPID", "")}
                    frame["business"] = {
                        "language": "zh_cn",
                        "domain": "iat",
                        "accent": "mandarin",
                        "vad_eos": 10000,  # 尾部静音判定 10s（长句不截断）
                    }
                await ws.send(json.dumps(frame, ensure_ascii=False))
                await asyncio.sleep(FRAME_INTERVAL)

        pusher = asyncio.create_task(push_frames())
        parts = []
        try:
            while True:
                msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
                obj = json.loads(msg)
                code = obj.get("code", -1)
                if code != 0:
                    # 10105=非法授权/凭证错、10163/10164 等=参数错、11200=引擎忙
                    raise ASRError(f"讯飞识别失败 code={code} msg={obj.get('message')}")
                data = obj.get("data") or {}
                result = data.get("result") or {}
                for ws_seg in result.get("ws") or []:
                    for cw in ws_seg.get("cw") or []:
                        parts.append(cw.get("w", ""))
                if data.get("status") == 2:
                    break
        finally:
            pusher.cancel()
        return "".join(parts).strip()
