import os
import re
import subprocess
import tempfile
import time
import urllib.parse

import gspread
from google import genai
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

SHEET_ID = "18BnNeCfMyrhDL-13DfTSxMQwFN6dexG6Rb6nDsZU2Mo"
SERVICE_ACCOUNT_FILE = "service_account.json"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "PASTE_KEY_HERE")
MODEL_NAME = "gemini-3.5-flash-lite"
BATCH_LIMIT = 5000

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=SCOPES)
gc = gspread.authorize(creds)
drive = build("drive", "v3", credentials=creds)
client = genai.Client(api_key=GEMINI_API_KEY)

ws = gc.open_by_key(SHEET_ID).sheet1
rows = ws.get_all_values()


def extract_id(url: str):
    m = re.search(r"/d/([a-zA-Z0-9_-]+)", url) or re.search(r"[?&]id=([a-zA-Z0-9_-]+)", url)
    return m.group(1) if m else None


def download_video(file_id: str, out_path: str):
    req = drive.files().get_media(fileId=file_id)
    with open(out_path, "wb") as f:
        dl = MediaIoBaseDownload(f, req)
        done = False
        while not done:
            _, done = dl.next_chunk()


def grab_frames(video_path: str, out_dir: str):
    cmd = [
        "ffmpeg", "-y", "-i", video_path,
        "-vf", "fps=1/3,scale=960:-1",
        "-vframes", "3",
        os.path.join(out_dir, "frame_%02d.jpg"),
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return sorted(
        os.path.join(out_dir, fn)
        for fn in os.listdir(out_dir)
        if fn.endswith(".jpg")
    )


done_count = 0
for idx in range(1, len(rows)):
    if done_count >= BATCH_LIMIT:
        break
    link = rows[idx][0].strip() if len(rows[idx]) > 0 else ""
    existing = rows[idx][1].strip() if len(rows[idx]) > 1 else ""
    row_num = idx + 1
    if not link or (existing and not existing.startswith("Error:")):
        continue

    file_id = extract_id(link)
    if not file_id:
        ws.update(values=[["Invalid Drive link", ""]], range_name=f"B{row_num}:C{row_num}")
        continue

    with tempfile.TemporaryDirectory() as tmp:
        vid_path = os.path.join(tmp, "video.mp4")
        try:
            download_video(file_id, vid_path)
            frames = grab_frames(vid_path, tmp)
            if not frames:
                ws.update(values=[["Frame grab failed", ""]], range_name=f"B{row_num}:C{row_num}")
                continue

            uploaded = [client.files.upload(file=p) for p in frames]
            prompt = (
                "Identify the main retail product shown across these frames "
                "(include brand/type if visible). Reply with ONLY the product name."
            )
            resp = client.models.generate_content(model=MODEL_NAME, contents=[*uploaded, prompt])
            product = (resp.text or "Unknown").strip().strip('"')
            for u in uploaded:
                client.files.delete(name=u.name)

            search_url = f"https://www.flipkart.com/search?q={urllib.parse.quote(product)}"
            ws.update(values=[[product, search_url]], range_name=f"B{row_num}:C{row_num}")
            print(f"Row {row_num}: {product}")
            done_count += 1
            time.sleep(1)
        except Exception as e:
            ws.update(values=[[f"Error: {str(e)[:100]}", ""]], range_name=f"B{row_num}:C{row_num}")
            print(f"Row {row_num} failed: {e}")
