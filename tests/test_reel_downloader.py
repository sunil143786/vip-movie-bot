"""Isolated tests of the public Reel downloader; no Telegram or Instagram calls."""
import ast
import asyncio
import logging
import json
import shutil
import subprocess
import os
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from urllib.parse import urlparse

# Also allow execution from the isolated development checkout.
root = Path(__file__).resolve().parent
source = root / "bot.py" if (root / "bot.py").exists() else root.parent / "bot.py"
names = {"reel_enabled", "instagram_url", "canonical_reel", "fetch_public_reel",
         "start_reel_download", "reel_worker", "reel_command", "reel_menu", "reel_has_audio", "reel_audio_caption"}
nodes = [n for n in ast.parse(source.read_text()).body
         if (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names)
         or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id.startswith("REEL_") for t in n.targets))]
g = dict(asyncio=asyncio, logging=logging, json=json, os=os, time=time, urlparse=urlparse)
exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), "exec"), g)

URL = "https://www.instagram.com/reel/abc_DEF-123/"

class ReelTests(unittest.IsolatedAsyncioTestCase):
    def test_canonical_and_tracking_removed(self):
        for url in (URL, URL+"?igsh=SECRET#tracking", "https://instagram.com/reels/abc_DEF-123"):
            self.assertEqual(g["canonical_reel"](url), URL)
        for url in ("https://instagram.com.evil/reel/abc/", "http://instagram.com/reel/abc/",
                    "https://www.instagram.com@127.0.0.1/reel/a/", "https://127.0.0.1/",
                    "https://instagram.com:443/reel/a/", "https://instagram.com/share/reel/a/",
                    "https://instagram.com/p/a/", "https://instagram.com/reel/%2Fetc/",
                    "https://instagram.com/reel/a/ https://evil.test", "file:///etc/passwd"):
            self.assertIsNone(g["canonical_reel"](url), url)

    async def test_process_uses_fixed_arguments_no_secrets_and_checks_mp4(self):
        with tempfile.TemporaryDirectory() as folder:
            mp4=Path(folder)/"reel.mp4"
            mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42"+b"sample")
            proc=NS(returncode=0,wait=AsyncMock(return_value=0))
            with patch.object(asyncio,"create_subprocess_exec",AsyncMock(return_value=proc)) as spawn:
                self.assertEqual(await g["fetch_public_reel"](URL,folder),mp4)
                args=spawn.await_args.args
                kwargs=spawn.await_args.kwargs
                self.assertEqual(args[-2:],("--",URL))
                selector=args[args.index("--format")+1]
                self.assertIn("+bestaudio",selector)
                self.assertIn("--merge-output-format",args)
                self.assertTrue(kwargs["start_new_session"])
                self.assertIn("--ignore-config",args)
                self.assertIn("--no-cookies",args)
                self.assertIn("--no-cookies-from-browser",args)
                self.assertEqual(set(kwargs["env"]),{"PATH","HOME","LANG"})
                self.assertNotIn("shell",kwargs)
                self.assertFalse("BOT_TOKEN" in kwargs["env"])
                mp4.write_bytes(b"not a video")
                with self.assertRaises(ValueError):
                    await g["fetch_public_reel"](URL,folder)

    async def test_timeout_kills_child_process(self):
        with tempfile.TemporaryDirectory() as folder:
            proc=NS(returncode=None,pid=12345)
            async def wait():
                if proc.returncode is None:
                    await asyncio.sleep(60)
                return proc.returncode
            proc.wait=AsyncMock(side_effect=wait)
            def kill():
                proc.returncode=-9
            proc.kill=kill
            with patch.object(asyncio,"create_subprocess_exec",AsyncMock(return_value=proc)),patch.dict(g,REEL_DOWNLOAD_TIMEOUT=.01),patch.object(os,"killpg",side_effect=lambda *a:kill()) as kill_group:
                with self.assertRaises(asyncio.TimeoutError):
                    await g["fetch_public_reel"](URL,folder)
            self.assertEqual(proc.returncode,-9)
            kill_group.assert_called_once()

    async def test_worker_does_not_block_and_single_slot(self):
        tasks=[]
        release=asyncio.Event()
        entered=asyncio.Event()
        async def worker(m,url,state,uid):
            entered.set()
            try: await release.wait()
            finally: state["active"].discard(uid)
        def schedule(coro,**kw):
            tasks.append(asyncio.create_task(coro))
        m=NS(reply_text=AsyncMock())
        u=NS(effective_message=m,effective_user=NS(id=10),effective_chat=NS(type="private"))
        c=NS(bot_data={},application=NS(create_task=schedule))
        with patch.dict(g,reel_worker=worker),patch.dict(os.environ,REELS_ENABLED="1"):
            try:
                await g["start_reel_download"](u,c,URL)
                await asyncio.wait_for(entered.wait(),1)
                self.assertFalse(release.is_set())
                self.assertEqual(c.bot_data["_reel_jobs"]["active"],{10})
                await g["start_reel_download"](u,c,URL)
                self.assertIn("already",m.reply_text.await_args.args[0])
                u.effective_user.id=11
                await g["start_reel_download"](u,c,URL)
                self.assertIn("busy",m.reply_text.await_args.args[0])
                self.assertEqual(len(tasks),1)
            finally:
                release.set()
                await asyncio.gather(*tasks)
        self.assertEqual(c.bot_data["_reel_jobs"]["active"],set())

    async def test_invalid_and_disabled_never_schedule(self):
        m=NS(reply_text=AsyncMock())
        u=NS(effective_message=m,effective_user=NS(id=10),effective_chat=NS(type="private"))
        c=NS(bot_data={},application=NS(create_task=lambda *a,**k:self.fail("unexpected task")))
        with patch.dict(os.environ,REELS_ENABLED="1"):
            await g["start_reel_download"](u,c,"https://evil.test/reel/a")
        self.assertIn("full public Instagram",m.reply_text.await_args.args[0])
        with patch.dict(os.environ,REELS_ENABLED="0"):
            await g["start_reel_download"](u,c,URL)
        self.assertIn("unavailable",m.reply_text.await_args.args[0])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"FFmpeg/FFprobe required")
    async def test_actual_audio_and_silent_mp4(self):
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder)
            video=folder/"video.mp4"
            audio=folder/"audio.m4a"
            merged=folder/"merged.mp4"
            def ffmpeg(*args):
                subprocess.run(["ffmpeg","-nostdin","-v","error","-y",*map(str,args)],check=True,timeout=10)
            await asyncio.to_thread(ffmpeg,"-f","lavfi","-i","color=c=black:s=32x32:r=10:d=0.5","-an","-c:v","mpeg4",video)
            await asyncio.to_thread(ffmpeg,"-f","lavfi","-i","sine=frequency=440:duration=0.5","-c:a","aac",audio)
            await asyncio.to_thread(ffmpeg,"-i",video,"-i",audio,"-map","0:v","-map","1:a","-c","copy",merged)
            self.assertIs(await g["reel_has_audio"](video),False)
            self.assertIs(await g["reel_has_audio"](merged),True)
            self.assertIn("unmute",g["reel_audio_caption"](True))
            self.assertIn("No audio track",g["reel_audio_caption"](False))
            self.assertIsNone(await g["reel_has_audio"](folder/"missing.mp4"))

    async def test_failure_frees_slot(self):
        progress=NS(edit_text=AsyncMock(),delete=AsyncMock())
        m=NS(reply_text=AsyncMock(return_value=progress))
        state={"active":{10}}
        with patch.dict(g,fetch_public_reel=AsyncMock(side_effect=ValueError("blocked"))):
            await g["reel_worker"](m,URL,state,10)
        self.assertFalse(state["active"])
        progress.edit_text.assert_awaited_once()
        self.assertIn("unavailable",progress.edit_text.await_args.args[0])

if __name__=="__main__":
    unittest.main()
