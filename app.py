# app.py

import os
import base64
import json
import time
from flask import Flask, request, jsonify, send_file
import google.generativeai as genai
import websocket
import datetime
import hashlib
import hmac
from urllib.parse import urlencode
import ssl
from wsgiref.handlers import format_date_time
from time import mktime
import _thread as thread

# --- Flask App 初始化 ---
app = Flask(__name__)

# --- 从环境变量中安全地获取API密钥 ---
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
XF_APPID = os.environ.get("XF_APPID")
XF_APIKey = os.environ.get("XF_APIKey")
XF_APISecret = os.environ.get("XF_APISecret")

# --- 初始化AI模型 ---
try:
    if GEMINI_API_KEY:
        genai.configure(api_key=GEMINI_API_KEY)
        gemini_model = genai.GenerativeModel('gemini-pro')
        print("Gemini model initialized successfully.")
    else:
        gemini_model = None
        print("Gemini API Key not found in environment variables.")
except Exception as e:
    print(f"Failed to initialize Gemini model: {e}")
    gemini_model = None

# --- 创建一个简单的“心跳”接口，用于测试服务是否在线 ---
@app.route('/')
def home():
    return "AI伴读机后端服务已准备就绪！"

# --- 核心的“AI拆书并生成音频”接口 ---
@app.route('/generate-story-audio', methods=['POST'])
def generate_story_audio():
    if not gemini_model:
        return jsonify({"error": "Gemini model is not available."}), 500
    if not all([XF_APPID, XF_APIKey, XF_APISecret]):
         return jsonify({"error": "Xunfei API credentials are not configured."}), 500

    # 1. 从请求中获取故事原文
    data = request.json
    story_text = data.get('story_text')
    if not story_text:
        return jsonify({"error": "Missing 'story_text' in request body."}), 400

    # 2. 调用Gemini进行AI拆书
    print("Step 1: Calling Gemini to generate script...")
    try:
        # --- 完整的Gemini Prompt ---
        prompt = f"""
        你是一位顶级的儿童故事剧本编剧，为一款名为“父与子AI伴读机”的产品工作。
        你的任务是将我提供的儿童故事原文，改编成一个结构化的JSON剧本。
        剧本是一个包含多个对象的列表。每个对象代表一个音频片段，必须包含'role'和'text'两个键。

        'role'的可用值如下:
        - "narrator": 爸爸的旁白，用于讲述故事背景和情节。
        - "son": 儿子的插话，用于表达孩子气的惊奇、共情或简单的疑问。
        - "ai_question": AI爸爸的启发式提问，用于在故事关键节点引导孩子思考。问题应该是开放式的。

        改编要求:
        1. 将原文分解成多个'narrator'片段。
        2. 在情节转折或情感高潮处，巧妙地插入'son'的插话。
        3. 在故事的核心教育点（例如角色面临选择、情感变化时），插入1-2个深刻的'ai_question'。
        4. 确保输出是严格的JSON格式，列表形式。

        这是故事原文:
        ---
        {story_text}
        ---
        请开始创作剧本:
        """
        response = gemini_model.generate_content(prompt)
        clean_response = response.text.replace("```json", "").replace("```", "").strip()
        script = json.loads(clean_response)
    except Exception as e:
        print(f"Gemini API error: {e}")
        return jsonify({"error": f"Failed to generate script from Gemini: {e}"}), 500

    # 3. 调用讯飞API，将第一句台词合成为音频
    print("Step 2: Calling Xunfei TTS for the first segment...")
    if not script:
        return jsonify({"error": "Generated script is empty."}), 500
        
    first_segment_text = script[0].get("text", "你好，故事开始了。")
    # 在云环境中，文件名需要是唯一的，以防并发请求冲突
    output_filename = f"temp_{int(time.time() * 1000)}.mp3"
    
    try:
        tts_client = TTS_Client(XF_APPID, XF_APIKey, XF_APISecret)
        tts_client.synthesize(first_segment_text, output_filename, voice="xiaoyu")
        while tts_client.is_synthesizing:
            time.sleep(0.1)
    except Exception as e:
        print(f"Xunfei TTS API error: {e}")
        return jsonify({"error": f"Failed to synthesize audio from Xunfei: {e}"}), 500

    # 4. 将生成的音频文件返回给用户
    print("Step 3: Sending audio file back to user...")
    try:
        return send_file(output_filename, mimetype='audio/mpeg', as_attachment=True)
    finally:
        # 确保在返回后删除临时文件
        if os.path.exists(output_filename):
            os.remove(output_filename)

# --- 完整的讯飞TTS客户端代码 ---
class TTS_Client:
    def __init__(self, APPID, APIKey, APISecret):
        self.APPID, self.APIKey, self.APISecret = APPID, APIKey, APISecret
        self.is_synthesizing = False
    def synthesize(self, text, output_file, voice="xiaoyan"):
        self.is_synthesizing = True
        if os.path.exists(output_file): os.remove(output_file)
        wsParam = Ws_Param_TTS(self.APPID, self.APIKey, self.APISecret, text, voice)
        wsUrl = wsParam.create_url()
        ws = websocket.WebSocketApp(wsUrl, on_message=lambda ws, msg: self.on_message(ws, msg, output_file), on_error=self.on_error, on_close=self.on_close)
        ws.on_open = lambda ws: self.on_open(ws, wsParam)
        ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
    def on_message(self, ws, message, output_file):
        try:
            message =json.loads(message)
            if message["code"] == 0:
                audio = base64.b64decode(message["data"]["audio"])
                with open(output_file, 'ab') as f: f.write(audio)
                if message["data"]["status"] == 2: ws.close()
            else: print(f"!!! TTS Error: {message.get('message')}"); ws.close()
        except Exception as e: print(f"!!! TTS Parse Error: {e}"); ws.close()
    def on_open(self, ws, wsParam):
        thread.start_new_thread(lambda: ws.send(json.dumps({"common": wsParam.CommonArgs, "business": wsParam.BusinessArgs, "data": wsParam.Data})), ())
    def on_error(self, ws, error): print(f"!!! TTS Websocket Error: {error}"); self.is_synthesizing = False
    def on_close(self, ws, a, b): self.is_synthesizing = False

class Ws_Param_TTS:
    def __init__(self, APPID, APIKey, APISecret, Text, Voice):
        self.APPID, self.APIKey, self.APISecret, self.Text = APPID, APIKey, APISecret, Text
        self.CommonArgs = {"app_id": self.APPID}
        self.BusinessArgs = {"aue": "lame", "sfl": 1, "auf": "audio/L16;rate=16000", "vcn": Voice, "tte": "utf8"}
        self.Data = {"status": 2, "text": str(base64.b64encode(self.Text.encode('utf-8')), "UTF-8")}
    def create_url(self):
        url, now, date = 'wss://tts-api.xfyun.cn/v2/tts', datetime.now(), format_date_time(mktime(datetime.now().timetuple()))
        signature_origin = f"host: ws-api.xfyun.cn\ndate: {date}\nGET /v2/tts HTTP/1.1"
        signature_sha = hmac.new(self.APISecret.encode('utf-8'), signature_origin.encode('utf-8'), digestmod=hashlib.sha256).digest()
        signature_sha_base64 = base64.b64encode(signature_sha).decode(encoding='utf-8')
        authorization_origin = f'api_key="{self.APIKey}", algorithm="hmac-sha256", headers="host date request-line", signature="{signature_sha_base64}"'
        authorization = base64.b64encode(authorization_origin.encode('utf-8')).decode(encoding='utf-8')
        return url + '?' + urlencode({"authorization": authorization, "date": date, "host": "ws-api.xfyun.cn"})

if __name__ == '__main__':
    # 云平台部署时，会使用更专业的服务器，而不是Flask自带的这个
    # 这行代码主要是为了方便我们在本地快速测试
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5001)))

