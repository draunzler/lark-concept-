"""
lark — Voice-driven PC Automation with AGGRESSIVE Tool-First Approach
======================================================================
Features:
  • Live voice capture → local Qwen ASR → local Qwen3-VL-4B-Instruct LLM planning
  • TOOL-FIRST PRIORITY: Execute 95%+ of actions using Windows automation tools
  • NO SCREENSHOTS BY DEFAULT: Vision model ONLY for exceptional cases
  • Enhanced Windows integration with Win32 APIs, keyboard shortcuts, and PowerShell
  • 36+ action types covering apps, URLs, typing, mouse, files, media, system
  • Vision fallback ONLY when tools demonstrably fail or for visual recognition tasks
  • Sleek semi-transparent overlay UI with waveform visualizer

Dependencies (pip install …):
    torch torchvision torchaudio
    sounddevice numpy pillow pyautogui pyperclip
    transformers accelerate
    pywin32
    (Qwen3ASR wrapper — see qwen_asr.py)
"""

import os, json, time, subprocess, webbrowser, threading, queue, math, urllib.parse, base64
from pathlib import Path
from io import BytesIO
from PIL import Image
import numpy as np
import sounddevice as sd
import pyautogui, pyperclip, shutil, tkinter as tk
from tkinter import font as tkfont
import torch
from transformers import Qwen3VLForConditionalGeneration, AutoProcessor

# Windows-specific imports
try:
    import win32gui
    import win32con
    import win32process
    import win32api
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False
    print("[WARNING] pywin32 not installed. Some Windows features will be limited.")

# ─── optional: load .env ───────────────────────────────────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ─── Local Qwen3-VL Vision LLM ────────────────────────────────────────────
QWEN_MODEL_NAME = "Qwen/Qwen3-VL-4B-Instruct"

print(f"[lark] Loading Vision LLM '{QWEN_MODEL_NAME}'...")

_llm_model = Qwen3VLForConditionalGeneration.from_pretrained(
    QWEN_MODEL_NAME,
    torch_dtype="auto",
    device_map="auto"
)
_llm_processor = AutoProcessor.from_pretrained(QWEN_MODEL_NAME)
_llm_model.eval()
_llm_device = _llm_model.device
print(f"[lark] Vision LLM loaded on device: {_llm_device}")

# ─── ASR ───────────────────────────────────────────────────────────────────
from qwen_asr import Qwen3ASRModel

device = "cuda" if torch.cuda.is_available() else "cpu"
asr_model = Qwen3ASRModel.from_pretrained(
    "Qwen/Qwen3-ASR-1.7B",
    device_map=device,
    torch_dtype=torch.float16 if device == "cuda" else torch.float32,
)

# ═══════════════════════════════════════════════════════════════════════════
# ENHANCED WINDOWS UTILITIES
# ═══════════════════════════════════════════════════════════════════════════

def get_window_by_title(title_substring: str):
    """Find window handle by partial title match."""
    if not HAS_WIN32:
        return None
    
    def callback(hwnd, windows):
        if win32gui.IsWindowVisible(hwnd):
            window_title = win32gui.GetWindowText(hwnd)
            if title_substring.lower() in window_title.lower():
                windows.append(hwnd)
        return True
    
    windows = []
    win32gui.EnumWindows(callback, windows)
    return windows[0] if windows else None


def focus_window_by_handle(hwnd):
    """Bring window to foreground using handle."""
    if not HAS_WIN32 or not hwnd:
        return False
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
        return True
    except:
        return False


def list_open_windows():
    """Get list of all visible windows with titles."""
    if not HAS_WIN32:
        return []
    
    def callback(hwnd, windows):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            if title:
                windows.append((hwnd, title))
        return True
    
    windows = []
    win32gui.EnumWindows(callback, windows)
    return windows


def get_process_name(hwnd):
    """Get process name from window handle."""
    if not HAS_WIN32:
        return None
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ, False, pid)
        exe = win32process.GetModuleFileNameEx(handle, 0)
        return os.path.basename(exe)
    except:
        return None


def execute_powershell(command: str, timeout: int = 10):
    """Execute PowerShell command and return output."""
    try:
        result = subprocess.run(
            ["powershell", "-Command", command],
            capture_output=True,
            text=True,
            timeout=timeout
        )
        return result.stdout.strip(), result.returncode == 0
    except subprocess.TimeoutExpired:
        return "", False
    except Exception as e:
        return str(e), False


# ═══════════════════════════════════════════════════════════════════════════
# PROMPT  — Tool-first with vision fallback strategy
# ═══════════════════════════════════════════════════════════════════════════

INITIAL_PLAN_PROMPT = """
You are lark, an advanced PC automation assistant for Windows with tool-first intelligence.

The user's voice command is: "{command}"

⚠️ CRITICAL STRATEGY: NEVER use screenshots or vision unless absolutely necessary!

🔧 USE TOOLS FIRST - Windows has powerful automation capabilities:
   • Keyboard shortcuts (Ctrl+C, Alt+F4, Win+R, etc.)
   • Direct application launching (open_app)
   • System commands and PowerShell
   • File operations and clipboard
   • Window management APIs

👁️ ONLY use vision-based actions if:
   • The UI is completely unknown and unpredictable
   • OCR or image recognition is explicitly needed
   • After ALL tool-based approaches have been exhausted

For 95% of tasks, tools are sufficient. DO NOT default to vision mode!

You will produce an INITIAL action plan using available automation actions.
Your plan should be COMPLETE and SPECIFIC - include all steps needed to accomplish the task.

OUTPUT: a single valid JSON object, NO markdown, NO extra text, NO explanation.

{{
  "steps": [
    {{
      "action": "<action_name>",
      "params": {{ <params> }},
      "confirmation_needed": <true|false>,
      "delay_after": <seconds>,
      "requires_vision": <true|false>
    }}
  ],
  "requires_vision_fallback": <true|false>
}}

AVAILABLE ACTIONS (Tool-Based):

APPLICATIONS:
  open_app            {{"app":"Google Chrome|Notepad|Calculator|etc"}}
                      Uses Windows Search. Pass human-readable app name.
                      Set delay_after to 3-4 seconds for app to fully load.
  
  focus_window        {{"title":"partial window title"}}
                      Brings existing window to front using Win32 API.
  
  close_window        {{"title":"partial window title"}}
                      Closes window by title.

WEB & SEARCH:
  open_url            {{"url":"https://..."}}
  web_search          {{"query":"...","engine":"google|bing|duckduckgo"}}

KEYBOARD & INPUT:
  type_text           {{"text":"...","delay":0.03}}
  type_and_submit     {{"text":"...","delay":0.03}}
                      Types text and presses Enter.
  press_key           {{"key":"enter|backspace|escape|tab|space|win|..."}}
  hotkey              {{"keys":["ctrl","c"]}}
                      Common: ["ctrl","c"], ["ctrl","v"], ["alt","tab"], ["win","r"]

MOUSE (Use only when necessary):
  click               {{"x":<int>,"y":<int>}}
  right_click         {{"x":<int>,"y":<int>}}
  double_click        {{"x":<int>,"y":<int>}}
  scroll              {{"x":<int>,"y":<int>,"amount":<int>}}

CLIPBOARD:
  clipboard_copy      {{"text":"..."}}
  clipboard_paste     {{}}

FILES & FOLDERS:
  open_file           {{"path":"C:\\path\\to\\file.txt"}}
  file_create         {{"path":"...","content":"..."}}
  file_delete         {{"path":"..."}}
  file_rename         {{"old_path":"...","new_path":"..."}}
  file_copy           {{"src":"...","dst":"..."}}
  file_move           {{"src":"...","dst":"..."}}
  folder_create       {{"path":"..."}}
  file_list           {{"path":"C:\\Users\\..."}}
  
  open_explorer       {{"path":"C:\\Users\\..."}}
                      Opens Windows Explorer at path.

SYSTEM:
  run_command         {{"cmd":"shell command"}}
                      Execute cmd.exe or PowerShell command.
  
  powershell          {{"script":"PowerShell script"}}
                      Execute PowerShell directly.
  
  system_shutdown     {{"delay_minutes":0}}
  system_restart      {{"delay_minutes":0}}
  system_sleep        {{}}
  system_lock         {{}}

MEDIA:
  media_play_pause    {{}}
  media_next          {{}}
  media_prev          {{}}
  media_volume_up     {{"amount":1}}
  media_volume_down   {{"amount":1}}
  media_mute          {{}}

UTILITY:
  take_screenshot     {{"path":"C:\\path\\screenshot.png"}}
  wait                {{"seconds":1}}
  
  check_window_exists {{"title":"partial title"}}
                      Returns true/false if window exists.

COMPLETION:
  done                {{}}   ← Task complete
  vision_fallback     {{"reason":"why tools failed"}}   ← Switch to vision mode
  none                {{}}   ← Cannot execute

RULES FOR TOOL-FIRST APPROACH:

1. NEVER USE VISION FOR THESE COMMON TASKS:
   X Opening applications (use open_app or Win+R)
   X Typing text (use type_text or clipboard)
   X Navigating URLs (use keyboard shortcuts)
   X File operations (use file_* actions)
   X Closing windows (use Alt+F4 or close_window)
   X Switching apps (use Alt+Tab or focus_window)
   X Taking screenshots (use take_screenshot action)
   X System controls (use system_* or media_* actions)
   X Web searches (use web_search action)
   X Media playback (use media_* actions)

2. ALWAYS PREFER AUTOMATION:
   ✓ Use keyboard shortcuts instead of clicking (>90% of tasks)
   ✓ Use Win+R run dialog for instant app launches
   ✓ Use hotkeys for common operations (Ctrl+S, Ctrl+C, Alt+F4)
   ✓ Use focus_window to switch between already-open apps
   ✓ Use PowerShell for system queries and automation
   ✓ Use clipboard for complex text input

3. COMMON TASK PATTERNS (NO VISION NEEDED):
   • Open Chrome → open_app + delay_after:3
   • Go to website → hotkey(ctrl+l) + type_and_submit("url")
   • Search web → web_search action
   • Save file → hotkey(ctrl+s)
   • Copy/paste → hotkey(ctrl+c) or clipboard actions
   • Close app → hotkey(alt+f4) or close_window
   • Switch apps → hotkey(alt+tab) or focus_window
   • Open file/folder → open_file or open_explorer
   • Run command → run_command or powershell
   • Media control → media_* actions (no clicking needed!)
   • Create/edit files → file_create, file_* actions
   • Volume control → media_volume_up/down/mute

4. ONLY USE VISION WHEN (rare, less than 5% of cases):
   • Interacting with custom/proprietary software with unknown UI
   • Reading specific on-screen information (OCR)
   • Game automation or graphical applications
   • User explicitly asks to "click on" something visual
   • After demonstrable tool failure (tried tools 2+ times)

5. CONFIRMATION NEEDED:
   Set confirmation_needed=true for:
   • file_delete, system_shutdown, system_restart
   • run_command with potentially destructive operations
   • Any operation that modifies/deletes data

6. WINDOWS-SPECIFIC OPTIMIZATIONS:
   • Win+R shortcut: fastest way to launch apps (notepad, calc, etc.)
   • Ctrl+Shift+Esc: instant Task Manager
   • Win+E: File Explorer
   • Win+L: Lock screen
   • Win+D: Show desktop
   • Alt+F4: Close current window
   • Alt+Tab: Switch windows
   • Ctrl+Shift+N: New folder in Explorer

EXAMPLE PLANS (ALL TOOL-BASED, NO VISION):

✅ Command: "Open Chrome and go to YouTube"
{{
  "steps": [
    {{"action":"open_app","params":{{"app":"Google Chrome"}},"delay_after":3,"requires_vision":false}},
    {{"action":"hotkey","params":{{"keys":["ctrl","l"]}},"delay_after":0.5,"requires_vision":false}},
    {{"action":"type_and_submit","params":{{"text":"youtube.com"}},"delay_after":2,"requires_vision":false}},
    {{"action":"done","params":{{}}}}
  ],
  "requires_vision_fallback": false
}}

✅ Command: "Create a text file called notes.txt on desktop and write hello world"
{{
  "steps": [
    {{"action":"file_create","params":{{"path":"C:\\Users\\%USERNAME%\\Desktop\\notes.txt","content":"hello world"}},"requires_vision":false}},
    {{"action":"done","params":{{}}}}
  ],
  "requires_vision_fallback": false
}}

✅ Command: "Take a screenshot and save it"
{{
  "steps": [
    {{"action":"take_screenshot","params":{{"path":"C:\\Users\\%USERNAME%\\Pictures\\screenshot.png"}},"requires_vision":false}},
    {{"action":"done","params":{{}}}}
  ],
  "requires_vision_fallback": false
}}

✅ Command: "Search Google for Python tutorials"
{{
  "steps": [
    {{"action":"web_search","params":{{"query":"Python tutorials","engine":"google"}},"requires_vision":false}},
    {{"action":"done","params":{{}}}}
  ],
  "requires_vision_fallback": false
}}

✅ Command: "Open Notepad and type hello"
{{
  "steps": [
    {{"action":"open_app","params":{{"app":"Notepad"}},"delay_after":2,"requires_vision":false}},
    {{"action":"type_text","params":{{"text":"hello"}},"delay_after":0.5,"requires_vision":false}},
    {{"action":"done","params":{{}}}}
  ],
  "requires_vision_fallback": false
}}

✅ Command: "Close all Chrome windows"
{{
  "steps": [
    {{"action":"close_window","params":{{"title":"Chrome"}},"requires_vision":false}},
    {{"action":"done","params":{{}}}}
  ],
  "requires_vision_fallback": false
}}

✅ Command: "Increase volume"
{{
  "steps": [
    {{"action":"media_volume_up","params":{{"amount":3}},"requires_vision":false}},
    {{"action":"done","params":{{}}}}
  ],
  "requires_vision_fallback": false
}}

❌ BAD EXAMPLE (Don't do this - no vision needed!):
{{
  "steps": [
    {{"action":"vision_fallback","params":{{"reason":"need to see screen"}}}}
  ],
  "requires_vision_fallback": true
}}

Now generate the plan for: "{command}"
"""

VISION_FALLBACK_PROMPT = """
You are lark in VISION MODE. Tool-based automation failed or is insufficient for this task.

Original command: "{original_command}"
Steps completed so far: {completed_steps}
Reason for vision fallback: {fallback_reason}

You can now SEE the current screen in the image provided.
Screen resolution: {width}x{height}

Based on the screenshot, decide the next action. You can use:
1. Vision-guided mouse actions (click coordinates you see)
2. Return to tool-based actions if the screen state allows it
3. Mark task as complete or failed

OUTPUT EXACTLY ONE step as JSON:
{{
  "action": "<action>",
  "params": {{ ... }},
  "confirmation_needed": false,
  "delay_after": <seconds>,
  "back_to_tools": <true|false>
}}

If task is done: {{"action":"done","params":{{}},"back_to_tools":false}}
If stuck: {{"action":"none","params":{{}},"back_to_tools":false}}
If you can return to tools: {{"action":"<tool_action>","params":{{...}},"back_to_tools":true}}

VISION GUIDELINES:
• Click coordinates must be within {width}x{height}
• Look carefully at UI elements in the screenshot
• Estimate pixel coordinates based on visual layout
• After clicking, wait 1-2 seconds for response
• NEVER click the same spot twice
• If something doesn't work, try a different approach
• Output ONLY JSON, no explanation
"""

# ═══════════════════════════════════════════════════════════════════════════
# AUDIO
# ═══════════════════════════════════════════════════════════════════════════

def capture_audio(duration=12, fs=16000, stop_event: threading.Event = None):
    """Record mic until stop_event is set or max duration reached."""
    buf = sd.rec(int(duration * fs), samplerate=fs, channels=1, dtype='float32')
    frames_recorded = 0
    while frames_recorded < int(duration * fs):
        if stop_event and stop_event.is_set():
            break
        time.sleep(0.1)
        frames_recorded = int(sd.rec.idx) if hasattr(sd.rec, 'idx') else frames_recorded + int(0.1 * fs)
    sd.stop()
    sd.wait()
    flat = buf.flatten()
    nonzero_indices = np.nonzero(flat)[0]
    end = nonzero_indices[-1] + 1 if len(nonzero_indices) else len(flat)
    return flat[:end], fs


def transcribe_audio(audio, sr):
    try:
        results = asr_model.transcribe(audio=(audio, sr), language=None)
        if results and isinstance(results, list):
            r = results[0]
            return (r.text.strip() if hasattr(r, 'text') else ""), (r.language if hasattr(r, 'language') else "?")
        return "", "?"
    except Exception as e:
        return "", "?"


# ═══════════════════════════════════════════════════════════════════════════
# LOCAL VISION LLM INFERENCE
# ═══════════════════════════════════════════════════════════════════════════

def _parse_json(text: str) -> dict:
    """Strip markdown fences and parse JSON."""
    t = text.strip()
    
    if t.startswith("```json"):
        t = t.split("```json", 1)[1].split("```", 1)[0].strip()
    elif t.startswith("```"):
        parts = t.split("```")
        t = parts[1].strip() if len(parts) > 1 else t
    
    start = t.find('{')
    end = t.rfind('}')
    
    if start != -1 and end != -1 and end > start:
        t = t[start:end+1]
    
    try:
        return json.loads(t)
    except json.JSONDecodeError as e:
        print(f"[JSON PARSE ERROR] Failed to parse: {t[:200]}...")
        print(f"[JSON PARSE ERROR] Error: {e}")
        raise


def _run_vision_llm(messages, image=None, max_new_tokens=1024):
    # 1. Ensure messages are in the list-of-dicts format required by VL processors
    formatted_messages = []
    for msg in messages:
        role = msg["role"]
        content = msg["content"]
        
        # If content is a simple string, wrap it in the expected list format
        if isinstance(content, str):
            new_content = [{"type": "text", "text": content}]
            # If an image is provided in the call, inject it into the first user message
            if image and role == "user" and not any(c['type'] == 'image' for c in new_content):
                new_content.insert(0, {"type": "image", "image": image})
            formatted_messages.append({"role": role, "content": new_content})
        else:
            # Content is already a list, use as-is
            formatted_messages.append(msg)

    # 2. Apply the chat template (this will now succeed)
    text = _llm_processor.apply_chat_template(
        formatted_messages, 
        tokenize=False, 
        add_generation_prompt=True
    )
    
    # 3. Process inputs (handling potential images)
    inputs = _llm_processor(
        text=[text], 
        images=image if image else None, 
        return_tensors="pt"
    ).to(_llm_device)

    # 4. Generate response
    generated_ids = _llm_model.generate(**inputs, max_new_tokens=max_new_tokens)
    
    # Trim the input tokens from the output
    generated_ids_trimmed = [
        out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs.input_ids, generated_ids)
    ]
    
    return _llm_processor.batch_decode(
        generated_ids_trimmed, 
        skip_special_tokens=True, 
        clean_up_tokenization_spaces=False
    )[0]

# ═══════════════════════════════════════════════════════════════════════════
# LLM CALLS
# ═══════════════════════════════════════════════════════════════════════════

def get_initial_plan(command: str) -> dict:
    """Get tool-first plan without vision."""
    prompt = INITIAL_PLAN_PROMPT.format(command=command)
    messages = [{"role": "user", "content": prompt}]

    try:
        raw = _run_vision_llm(messages, image=None, max_new_tokens=1024)
        print(f"[PLAN OUTPUT] {raw}")
        parsed = _parse_json(raw)
        
        if "action" in parsed and "steps" not in parsed:
            parsed = {"steps": [parsed], "requires_vision_fallback": False}
        
        for s in parsed.get("steps", []):
            s.setdefault("delay_after", 0)
            s.setdefault("confirmation_needed", False)
            s.setdefault("requires_vision", False)
        
        parsed.setdefault("requires_vision_fallback", False)
        return parsed
    except Exception as e:
        print(f"[PLAN ERROR] {e}")
        import traceback
        traceback.print_exc()
        return {
            "steps": [{"action": "none", "params": {}, "confirmation_needed": False, "delay_after": 0}],
            "requires_vision_fallback": False
        }


def get_vision_step(command: str, completed: list, screenshot_pil: Image.Image, fallback_reason: str = "") -> dict:
    """Get next step using vision (fallback mode)."""
    w, h = pyautogui.size()
    completed_txt = "\n".join(
        f"  {i+1}. {s['action']}({s.get('params', {})})" for i, s in enumerate(completed)
    )
    
    prompt = VISION_FALLBACK_PROMPT.format(
        original_command=command,
        completed_steps=completed_txt,
        fallback_reason=fallback_reason,
        width=w,
        height=h,
    )
    messages = [{"role": "user", "content": prompt}]

    try:
        raw = _run_vision_llm(messages, image=screenshot_pil, max_new_tokens=512)
        print(f"[VISION OUTPUT] {raw}")
        step = _parse_json(raw)
        
        if "steps" in step:
            step = step["steps"][0] if step["steps"] else {"action": "done", "params": {}}
        
        step.setdefault("delay_after", 0)
        step.setdefault("confirmation_needed", False)
        step.setdefault("back_to_tools", False)
        
        return step
    except Exception as e:
        print(f"[VISION ERROR] {e}")
        import traceback
        traceback.print_exc()
        return {"action": "none", "params": {}, "confirmation_needed": False, "delay_after": 0, "back_to_tools": False}


# ═══════════════════════════════════════════════════════════════════════════
# ENHANCED ACTION EXECUTOR
# ═══════════════════════════════════════════════════════════════════════════

def _build_search_url(query, engine="google"):
    q = urllib.parse.quote_plus(query)
    return {
        "google":     f"https://www.google.com/search?q={q}",
        "bing":       f"https://www.bing.com/search?q={q}",
        "duckduckgo": f"https://duckduckgo.com/?q={q}",
    }.get(engine, f"https://www.google.com/search?q={q}")


def _type_unicode(text):
    """Type text using clipboard for Unicode support."""
    pyperclip.copy(text)
    pyautogui.hotkey("ctrl", "v")


def execute_step(step: dict, confirm_callback=None) -> tuple[bool, str]:
    """
    Execute one step. Returns (success: bool, error_message: str).
    confirm_callback(action, params) → bool for confirmation UI.
    """
    action  = step.get("action", "none")
    params  = step.get("params", {})
    confirm = step.get("confirmation_needed", False)

    if action in ("done", "none", "vision_fallback"):
        return True, ""

    if confirm and confirm_callback:
        if not confirm_callback(action, params):
            return False, "User cancelled"

    try:
        # ── APPLICATIONS ──────────────────────────────────────────────────
        if action == "open_app":
            app_name = params.get("app", "")
            if app_name:
                pyautogui.press("win")
                time.sleep(1.2)
                pyautogui.typewrite(app_name, interval=0.04) if app_name.isascii() else _type_unicode(app_name)
                time.sleep(0.8)
                pyautogui.press("enter")

        elif action == "focus_window":
            title = params.get("title", "")
            hwnd = get_window_by_title(title)
            if hwnd and focus_window_by_handle(hwnd):
                return True, ""
            return False, f"Window '{title}' not found"

        elif action == "close_window":
            title = params.get("title", "")
            hwnd = get_window_by_title(title)
            if hwnd:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                return True, ""
            return False, f"Window '{title}' not found"

        elif action == "check_window_exists":
            title = params.get("title", "")
            hwnd = get_window_by_title(title)
            return hwnd is not None, ""

        # ── WEB & SEARCH ──────────────────────────────────────────────────
        elif action == "open_url":
            url = params.get("url", "")
            if url and not url.startswith(("http://", "https://")):
                url = "https://" + url
            webbrowser.open(url)

        elif action == "web_search":
            webbrowser.open(_build_search_url(params.get("query", ""), params.get("engine", "google")))

        # ── SYSTEM COMMANDS ───────────────────────────────────────────────
        elif action == "run_command":
            cmd = params.get("cmd", "")
            result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
            return result.returncode == 0, result.stderr if result.returncode != 0 else ""

        elif action == "powershell":
            script = params.get("script", "")
            output, success = execute_powershell(script)
            return success, output if not success else ""

        # ── KEYBOARD ──────────────────────────────────────────────────────
        elif action == "type_text":
            time.sleep(0.4)
            txt = params.get("text", "")
            d   = params.get("delay", 0.03)
            pyautogui.typewrite(txt, interval=d) if txt.isascii() else _type_unicode(txt)

        elif action == "type_and_submit":
            time.sleep(0.4)
            txt = params.get("text", "")
            d   = params.get("delay", 0.03)
            pyautogui.typewrite(txt, interval=d) if txt.isascii() else _type_unicode(txt)
            time.sleep(0.2)
            pyautogui.press("enter")

        elif action == "press_key":
            pyautogui.press(params.get("key", ""))

        elif action == "hotkey":
            keys = params.get("keys", [])
            if keys:
                pyautogui.hotkey(*keys)

        # ── MOUSE ─────────────────────────────────────────────────────────
        elif action == "click":
            pyautogui.click(params.get("x", 0), params.get("y", 0))

        elif action == "right_click":
            pyautogui.rightClick(params.get("x", 0), params.get("y", 0))

        elif action == "double_click":
            pyautogui.doubleClick(params.get("x", 0), params.get("y", 0))

        elif action == "scroll":
            x = params.get("x", pyautogui.size().width // 2)
            y = params.get("y", pyautogui.size().height // 2)
            pyautogui.moveTo(x, y)
            pyautogui.scroll(params.get("amount", -3))

        # ── CLIPBOARD ─────────────────────────────────────────────────────
        elif action == "clipboard_copy":
            pyperclip.copy(params.get("text", ""))

        elif action == "clipboard_paste":
            time.sleep(0.2)
            pyautogui.hotkey("ctrl", "v")

        # ── FILES ─────────────────────────────────────────────────────────
        elif action == "open_file":
            p = params.get("path", "")
            p = os.path.expandvars(p)  # Expand %USERNAME% etc.
            if os.path.exists(p):
                os.startfile(p)
            else:
                return False, f"File not found: {p}"

        elif action == "open_explorer":
            p = params.get("path", "")
            p = os.path.expandvars(p)
            if os.path.exists(p):
                os.startfile(p)
            else:
                return False, f"Path not found: {p}"

        elif action == "file_create":
            p = params.get("path", "")
            p = os.path.expandvars(p)
            Path(p).parent.mkdir(parents=True, exist_ok=True)
            Path(p).write_text(params.get("content", ""), encoding="utf-8")

        elif action == "file_delete":
            p = params.get("path", "")
            p = os.path.expandvars(p)
            if os.path.isdir(p):
                shutil.rmtree(p)
            elif os.path.exists(p):
                os.remove(p)
            else:
                return False, f"Path not found: {p}"

        elif action == "file_rename":
            old = os.path.expandvars(params.get("old_path", ""))
            new = os.path.expandvars(params.get("new_path", ""))
            if os.path.exists(old):
                os.rename(old, new)
            else:
                return False, f"File not found: {old}"

        elif action == "file_copy":
            src = os.path.expandvars(params.get("src", ""))
            dst = os.path.expandvars(params.get("dst", ""))
            if os.path.exists(src):
                shutil.copy2(src, dst)
            else:
                return False, f"Source not found: {src}"

        elif action == "file_move":
            src = os.path.expandvars(params.get("src", ""))
            dst = os.path.expandvars(params.get("dst", ""))
            if os.path.exists(src):
                shutil.move(src, dst)
            else:
                return False, f"Source not found: {src}"

        elif action == "file_list":
            p = params.get("path", "")
            p = os.path.expandvars(p)
            if os.path.exists(p):
                files = os.listdir(p)
                print(f"[FILES] {', '.join(files[:20])}")  # Print first 20
            else:
                return False, f"Path not found: {p}"

        elif action == "folder_create":
            p = params.get("path", "")
            p = os.path.expandvars(p)
            Path(p).mkdir(parents=True, exist_ok=True)

        # ── SYSTEM ────────────────────────────────────────────────────────
        elif action == "system_shutdown":
            os.system(f"shutdown /s /t {params.get('delay_minutes', 0) * 60}")

        elif action == "system_restart":
            os.system(f"shutdown /r /t {params.get('delay_minutes', 0) * 60}")

        elif action == "system_sleep":
            os.system("rundll32.exe powrprof.dll,SetSuspendState 0,1,0")

        elif action == "system_lock":
            os.system("rundll32 user32.dll,LockWorkStation")

        # ── MEDIA ─────────────────────────────────────────────────────────
        elif action == "media_play_pause":
            pyautogui.press("playpause")
        elif action == "media_next":
            pyautogui.press("nexttrack")
        elif action == "media_prev":
            pyautogui.press("prevtrack")
        elif action == "media_volume_up":
            for _ in range(params.get("amount", 1)):
                pyautogui.press("volumeup")
        elif action == "media_volume_down":
            for _ in range(params.get("amount", 1)):
                pyautogui.press("volumedown")
        elif action == "media_mute":
            pyautogui.press("volumemute")

        # ── SCREENSHOT ────────────────────────────────────────────────────
        elif action == "take_screenshot":
            p = params.get("path", os.path.join(
                os.path.expanduser("~"), "Pictures",
                f"screenshot_{int(time.time())}.png"))
            p = os.path.expandvars(p)
            Path(p).parent.mkdir(parents=True, exist_ok=True)
            pyautogui.screenshot(p)

        # ── WAIT ──────────────────────────────────────────────────────────
        elif action == "wait":
            time.sleep(params.get("seconds", 1))

        else:
            return False, f"Unknown action: {action}"

        return True, ""
        
    except Exception as e:
        return False, str(e)


# ═══════════════════════════════════════════════════════════════════════════
# TASK EXECUTION WITH TOOL-FIRST + VISION FALLBACK
# ═══════════════════════════════════════════════════════════════════════════

MAX_TOOL_RETRIES = 2
MAX_VISION_STEPS = 20


def run_task(command: str, log_fn=None, confirm_fn=None, overlay_root=None):
    """
    Execute task with tool-first approach and vision fallback.
    """
    def _log(msg):
        if log_fn:
            log_fn(msg)
        print(msg)

    def _take_clean_screenshot() -> Image.Image:
        """Hide overlay, grab screen, restore overlay."""
        if overlay_root:
            overlay_root.withdraw()
            overlay_root.update_idletasks()
        time.sleep(0.25)
        img = pyautogui.screenshot()
        if overlay_root:
            overlay_root.deiconify()
            overlay_root.lift()
            overlay_root.update_idletasks()
        return img

    _log(f"🧠 Planning tool-based execution...")
    plan = get_initial_plan(command)
    
    steps = plan.get("steps", [])
    all_completed = []
    step_num = 0
    
    vision_mode = False
    fallback_reason = ""

    # ── Execute tool-based steps ──────────────────────────────────────────
    for s in steps:
        if s.get("action") == "vision_fallback":
            vision_mode = True
            fallback_reason = s.get("params", {}).get("reason", "Tool approach insufficient")
            _log(f"🔄 Switching to vision mode: {fallback_reason}")
            break
        
        step_num += 1
        _log(f"▶ Step {step_num}: {s['action']} {s.get('params', {})}")
        
        # Try executing the step with retries
        success = False
        error_msg = ""
        
        for attempt in range(MAX_TOOL_RETRIES):
            ok, err = execute_step(s, confirm_callback=confirm_fn)
            if ok:
                success = True
                break
            else:
                error_msg = err
                if attempt < MAX_TOOL_RETRIES - 1:
                    _log(f"⚠ Retry {attempt + 1}/{MAX_TOOL_RETRIES}: {err}")
                    time.sleep(1)
        
        if not success:
            _log(f"⛔ Tool execution failed: {error_msg}")
            _log(f"🔄 Switching to vision fallback...")
            vision_mode = True
            fallback_reason = f"Tool '{s['action']}' failed: {error_msg}"
            break
        
        all_completed.append(s)
        d = s.get("delay_after", 0)
        if d > 0:
            _log(f"⏳ Waiting {d}s...")
            time.sleep(d)
        
        # Check if this step requires vision
        if s.get("requires_vision", False):
            vision_mode = True
            fallback_reason = "Step requires visual verification"
            _log(f"👁 Entering vision mode for GUI navigation...")
            break

    # ── Vision fallback mode ──────────────────────────────────────────────
    if vision_mode:
        _log("👁 Vision mode active - using screen analysis...")
        
        for vision_step in range(MAX_VISION_STEPS):
            img = _take_clean_screenshot()
            
            _log("🔍 Analyzing screen...")
            next_step = get_vision_step(command, all_completed, img, fallback_reason)
            
            act = next_step.get("action", "none")
            
            if act == "done":
                _log("✅ Task complete!")
                return
            if act == "none":
                _log("🚫 Vision mode unable to continue.")
                return
            
            # Check if we can return to tool mode
            if next_step.get("back_to_tools", False):
                _log("🔄 Returning to tool-based execution...")
                vision_mode = False
                fallback_reason = ""
            
            step_num += 1
            _log(f"▶ Vision step {step_num}: {act} {next_step.get('params', {})}")
            
            ok, err = execute_step(next_step, confirm_callback=confirm_fn)
            if not ok:
                _log(f"⛔ Vision step failed: {err}")
                return
            
            all_completed.append(next_step)
            d = next_step.get("delay_after", 0)
            if d > 0:
                _log(f"⏳ Waiting {d}s...")
                time.sleep(d)
        
        _log("⚠ Reached maximum vision steps.")
    else:
        _log("✅ Task completed using tools!")


# ═══════════════════════════════════════════════════════════════════════════
# UI (same as before with minor updates)
# ═══════════════════════════════════════════════════════════════════════════

class larkUI:
    BG          = "#0a0e1a"
    BG_PANEL    = "#111827"
    ACCENT      = "#00d4ff"
    ACCENT_DIM  = "#0077aa"
    TEXT        = "#e2e8f0"
    TEXT_DIM    = "#64748b"
    DANGER      = "#ef4444"
    SUCCESS     = "#22c55e"
    WARN        = "#f59e0b"

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("lark - Tool-First AI")
        self.root.configure(bg=self.BG)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        W, H = 420, 620
        self.root.geometry(f"{W}x{H}+{sw - W - 20}+20")
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.92)
        self.root.overrideredirect(True)
        self.root.bind("<ButtonPress-1>", self._on_drag_start)
        self.root.bind("<B1-Motion>",     self._on_drag_move)

        self.log_queue      = queue.Queue()
        self.confirm_queue  = queue.Queue()
        self.confirm_result = queue.Queue()

        self.recording    = False
        self.stop_record  = threading.Event()
        self.waveform_buf = np.zeros(200)
        self.task_running = False

        self._build_ui()
        self._poll_log()
        self._poll_confirm()

    def _build_ui(self):
        r = self.root

        # Title bar
        title_bar = tk.Frame(r, bg=self.BG, height=38)
        title_bar.pack(fill="x")
        title_bar.bind("<ButtonPress-1>", self._on_drag_start)
        title_bar.bind("<B1-Motion>",     self._on_drag_move)

        tk.Label(title_bar, text="◈  lark", bg=self.BG, fg=self.ACCENT,
                 font=("Consolas", 14, "bold"), anchor="w", pady=8, padx=14
                 ).pack(side="left")
        self.close_btn = tk.Label(title_bar, text="✕", bg=self.BG, fg=self.TEXT_DIM,
                                  font=("Consolas", 12), cursor="hand2", pady=8, padx=10)
        self.close_btn.pack(side="right")
        self.close_btn.bind("<Button-1>", lambda e: self.root.destroy())
        self.close_btn.bind("<Enter>",    lambda e: self.close_btn.config(fg=self.DANGER))
        self.close_btn.bind("<Leave>",    lambda e: self.close_btn.config(fg=self.TEXT_DIM))

        tk.Frame(r, bg=self.ACCENT, height=2).pack(fill="x")

        # Waveform
        self.wave_canvas = tk.Canvas(r, bg=self.BG_PANEL, height=70, highlightthickness=0)
        self.wave_canvas.pack(fill="x", pady=(8, 4), padx=12)
        self._draw_waveform()

        # Status + button
        btn_frame = tk.Frame(r, bg=self.BG)
        btn_frame.pack(pady=4)

        self.status_dot = tk.Label(btn_frame, text="●", bg=self.BG,
                                   fg=self.TEXT_DIM, font=("Consolas", 10))
        self.status_dot.pack(side="left", padx=(0, 6))

        self.status_lbl = tk.Label(btn_frame, text="Ready", bg=self.BG,
                                   fg=self.TEXT_DIM, font=("Consolas", 10))
        self.status_lbl.pack(side="left", padx=(0, 14))

        self.rec_btn = tk.Label(btn_frame, text="⏺  SPEAK", bg=self.ACCENT_DIM,
                                fg="#fff", font=("Consolas", 11, "bold"),
                                padx=18, pady=5, cursor="hand2", relief="flat", bd=0)
        self.rec_btn.pack(side="left")
        self.rec_btn.bind("<Button-1>", self._toggle_record)
        self.rec_btn.bind("<Enter>", lambda e: self.rec_btn.config(bg=self.ACCENT))
        self.rec_btn.bind("<Leave>", lambda e: self.rec_btn.config(
            bg="#c0392b" if self.recording else self.ACCENT_DIM))

        # Transcript
        self.transcript_lbl = tk.Label(r, text="", bg=self.BG, fg=self.TEXT,
                                       font=("Consolas", 11), wraplength=380,
                                       justify="left", anchor="w", padx=14)
        self.transcript_lbl.pack(pady=(6, 2), fill="x")

        # Log
        log_frame = tk.Frame(r, bg=self.BG_PANEL, bd=0)
        log_frame.pack(fill="both", expand=True, padx=12, pady=(4, 4))

        self.log_text = tk.Text(log_frame, bg=self.BG_PANEL, fg=self.TEXT,
                                font=("Consolas", 9), relief="flat", bd=0,
                                insertbackground=self.ACCENT, wrap="word",
                                state="disabled", exportselection=False)
        self.log_text.pack(fill="both", expand=True, padx=6, pady=6)
        self.log_text.tag_configure("step",  foreground=self.ACCENT)
        self.log_text.tag_configure("ok",    foreground=self.SUCCESS)
        self.log_text.tag_configure("warn",  foreground=self.WARN)
        self.log_text.tag_configure("error", foreground=self.DANGER)
        self.log_text.tag_configure("dim",   foreground=self.TEXT_DIM)

        # Confirmation panel
        self.confirm_frame = tk.Frame(r, bg=self.BG, bd=1, relief="groove",
                                      highlightbackground=self.WARN,
                                      highlightcolor=self.WARN, highlightthickness=1)

        self.confirm_action_lbl = tk.Label(self.confirm_frame, text="",
                                           bg=self.BG, fg=self.WARN,
                                           font=("Consolas", 10, "bold"),
                                           anchor="w", wraplength=380)
        self.confirm_action_lbl.pack(fill="x", padx=10, pady=(8, 2))

        self.confirm_params_lbl = tk.Label(self.confirm_frame, text="",
                                           bg=self.BG, fg=self.TEXT_DIM,
                                           font=("Consolas", 9),
                                           anchor="w", wraplength=380)
        self.confirm_params_lbl.pack(fill="x", padx=10)

        btn_row = tk.Frame(self.confirm_frame, bg=self.BG)
        btn_row.pack(pady=8)
        self.confirm_yes = tk.Label(btn_row, text="✓  YES", bg=self.SUCCESS,
                                    fg="#fff", font=("Consolas", 10, "bold"),
                                    padx=16, pady=4, cursor="hand2")
        self.confirm_yes.pack(side="left", padx=(0, 8))
        self.confirm_yes.bind("<Button-1>", lambda e: self._confirm_reply(True))

        self.confirm_no = tk.Label(btn_row, text="✕  NO", bg=self.DANGER,
                                   fg="#fff", font=("Consolas", 10, "bold"),
                                   padx=16, pady=4, cursor="hand2")
        self.confirm_no.pack(side="left")
        self.confirm_no.bind("<Button-1>", lambda e: self._confirm_reply(False))

        tk.Label(r, text="Tool-First • Vision Fallback • v2.0", bg=self.BG,
                 fg=self.TEXT_DIM, font=("Consolas", 8)
                 ).pack(side="bottom", pady=6)

    def _draw_waveform(self):
        c = self.wave_canvas
        c.delete("all")
        w = c.winfo_width() or 396
        h = c.winfo_height() or 70
        mid = h // 2
        n   = len(self.waveform_buf)
        step = max(1, w // n)
        color = self.ACCENT if self.recording else self.ACCENT_DIM

        points = []
        for i, v in enumerate(self.waveform_buf):
            x = i * step
            y = mid - int(v * mid * 6)
            points.extend([x, y])
        if len(points) >= 4:
            c.create_line(points, fill=color, width=1, smooth=True)

        c.create_line(0, mid, w, mid, fill=self.TEXT_DIM, width=1)
        self.root.after(33, self._draw_waveform)

    def _update_waveform(self, buf: np.ndarray):
        if len(buf) > 200:
            idx = np.linspace(0, len(buf) - 1, 200, dtype=int)
            self.waveform_buf = buf[idx]
        else:
            self.waveform_buf = np.pad(buf, (0, 200 - len(buf)))

    def _toggle_record(self, event=None):
        if self.task_running:
            return
        if not self.recording:
            self._start_record()
        else:
            self._stop_record()

    def _start_record(self):
        self.recording = True
        self.stop_record.clear()
        self.rec_btn.config(text="⏹  STOP", bg="#c0392b")
        self._set_status("Recording…", self.DANGER)
        self.transcript_lbl.config(text="")
        self._clear_log()

        def _rec_thread():
            fs = 16000
            duration = 30
            buf = sd.rec(int(duration * fs), samplerate=fs, channels=1, dtype='float32')
            start = time.time()
            while not self.stop_record.is_set() and (time.time() - start) < duration:
                time.sleep(0.05)
                elapsed = time.time() - start
                frames = int(elapsed * fs)
                if frames > 0 and frames <= len(buf):
                    self._update_waveform(buf[:frames].flatten())
            sd.stop()
            sd.wait()
            flat = buf.flatten()
            nz = np.nonzero(flat)[0]
            end = nz[-1] + 1 if len(nz) else len(flat)
            audio = flat[:end]

            self.recording = False
            self.rec_btn.config(text="⏺  SPEAK", bg=self.ACCENT_DIM)
            self.waveform_buf = np.zeros(200)

            if len(audio) < 100:
                self._set_status("No audio", self.WARN)
                return

            self._set_status("Transcribing…", self.ACCENT)
            text, lang = transcribe_audio(audio, fs)

            if not text:
                self._set_status("No speech", self.WARN)
                return

            self.transcript_lbl.config(text=f'🗣  "{text}"')
            self._set_status(f"Lang: {lang}", self.TEXT_DIM)

            if text.lower().strip() in ("exit", "quit", "stop", "bye"):
                self._log_msg("👋 Goodbye!", "ok")
                self.root.after(600, self.root.destroy)
                return

            self.task_running = True
            self.rec_btn.config(state="disabled")
            self._log_msg(f"Command: {text}", "step")
            run_task(
                text,
                log_fn=self._log_msg_threadsafe,
                confirm_fn=self._request_confirm,
                overlay_root=self.root,
            )
            self.task_running = False
            self.rec_btn.config(state="normal")
            self._set_status("Ready", self.TEXT_DIM)
            self.status_dot.config(fg=self.TEXT_DIM)

        threading.Thread(target=_rec_thread, daemon=True).start()

    def _stop_record(self):
        self.stop_record.set()

    def _set_status(self, text, color):
        self.status_lbl.config(text=text, fg=color)
        self.status_dot.config(fg=color)

    def _log_msg(self, msg, tag="dim"):
        self.log_text.config(state="normal")
        self.log_text.insert("end", msg + "\n", tag)
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def _log_msg_threadsafe(self, msg):
        tag = "dim"
        if msg.startswith("▶"):  tag = "step"
        elif msg.startswith(("✅", "✓")): tag = "ok"
        elif msg.startswith(("⛔", "🚫")): tag = "error"
        elif msg.startswith(("⏳", "👁", "🔍", "🔄")): tag = "warn"
        self.log_queue.put((msg, tag))

    def _poll_log(self):
        while not self.log_queue.empty():
            msg, tag = self.log_queue.get()
            self._log_msg(msg, tag)
        self.root.after(60, self._poll_log)

    def _clear_log(self):
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

    def _request_confirm(self, action, params) -> bool:
        self.confirm_queue.put((action, params))
        result = self.confirm_result.get()
        return result

    def _poll_confirm(self):
        if not self.confirm_queue.empty():
            action, params = self.confirm_queue.get()
            self.confirm_action_lbl.config(text=f"⚠  {action}")
            self.confirm_params_lbl.config(text=str(params))
            self.confirm_frame.pack(fill="x", padx=12, pady=(0, 6), before=self.log_text.master)
        self.root.after(60, self._poll_confirm)

    def _confirm_reply(self, accepted: bool):
        self.confirm_frame.pack_forget()
        self.confirm_result.put(accepted)

    def _on_drag_start(self, e):
        self._drag_x = e.x
        self._drag_y = e.y

    def _on_drag_move(self, e):
        dx = e.x - self._drag_x
        dy = e.y - self._drag_y
        x  = self.root.winfo_x() + dx
        y  = self.root.winfo_y() + dy
        self.root.geometry(f"+{x}+{y}")


def main():
    root = tk.Tk()
    app  = larkUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()