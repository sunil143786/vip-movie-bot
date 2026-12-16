import io
import math
import shutil
import struct
import subprocess
import time
import types
import unittest
import wave
from unittest.mock import AsyncMock,patch

from test_compat import bot
import voice_generator as voice

NS=types.SimpleNamespace


class TestVoiceEngine(unittest.TestCase):
    def test_language_and_length(self):
        self.assertEqual(voice.detect_language("नमस्ते"),"hi")
        self.assertEqual(voice.detect_language("Hello"),"en")
        for value,lang in [("", "hi"),("x"*301,"en"),("ok","invalid"),("😀","en")]:
            with self.subTest(value=value,lang=lang),self.assertRaises(ValueError):
                voice.validate_voice(value,lang)

    def test_no_shell_or_external_service(self):
        data="Hello; $(not a command)"
        with patch.object(voice.subprocess,"run",side_effect=[NS(stdout=b"RIFFfake"),NS(stdout=b"OggSfake")]) as process:
            self.assertEqual(voice.synthesize_voice(data,"en"),b"OggSfake")
        tts,encoder=process.call_args_list
        self.assertEqual(tts.args[0][0],"espeak-ng")
        self.assertEqual(tts.kwargs["input"],data.encode())
        self.assertNotIn(data,tts.args[0])
        self.assertEqual(encoder.args[0][0],"ffmpeg")
        self.assertIn("libopus",encoder.args[0])
        self.assertFalse(tts.kwargs.get("shell",False))

    def test_missing_synthesizer_safe_failure(self):
        with patch.object(voice.subprocess,"run",side_effect=FileNotFoundError("private diagnostic")):
            with self.assertRaisesRegex(voice.VoiceError,"Voice generation unavailable"):
                voice.synthesize_voice("hello","en")
        # A failed conversion returned the concurrency slot.
        with patch.object(voice.subprocess,"run",side_effect=[NS(stdout=b"RIFFfake"),NS(stdout=b"OggSfake")]):
            self.assertEqual(voice.synthesize_voice("hello","en"),b"OggSfake")

    @unittest.skipUnless(shutil.which("ffmpeg"),"FFmpeg is not installed locally")
    def test_real_opus_conversion(self):
        # Test the actual encoder locally; Docker installs the speech synthesizer.
        wav=io.BytesIO()
        with wave.open(wav,"wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(16000)
            samples=[int(2000*math.sin(2*math.pi*440*i/16000)) for i in range(1600)]
            file.writeframes(struct.pack("<"+"h"*len(samples),*samples))
        execute=subprocess.run
        def run(args,**kwargs):
            if args[0]=="espeak-ng":
                return NS(stdout=wav.getvalue())
            return execute(args,**kwargs)
        with patch.object(voice.subprocess,"run",side_effect=run):
            result=voice.synthesize_voice("Hello","en")
        self.assertTrue(result.startswith(b"OggS"))
        self.assertIn(b"OpusHead",result)


class TestVoiceMenu(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.premium=patch.object(bot,"active",return_value=True)
        self.premium.start()
        self.addCleanup(self.premium.stop)

    def context(self):
        m=NS(text="",reply_text=AsyncMock(),reply_voice=AsyncMock())
        u=NS(effective_user=NS(id=bot.ADMIN+100),effective_chat=NS(type="private"),effective_message=m)
        c=NS(args=[],user_data={})
        return u,c,m

    async def test_direct_hindi_command(self):
        u,c,m=self.context()
        c.args=["नमस्ते"]
        with patch.object(bot,"synthesize_voice",return_value=b"OggStest") as synth:
            await bot.voice_command(u,c)
        synth.assert_called_once_with("नमस्ते","hi")
        kwargs=m.reply_voice.await_args.kwargs
        self.assertEqual(kwargs["voice"].getvalue(),b"OggStest")
        self.assertEqual(kwargs["voice"].name,"voice.ogg")
        self.assertIn("Hindi",kwargs["caption"])

    async def test_next_text_voice_and_search_restored(self):
        u,c,m=self.context()
        c.user_data["font_until"]=time.time()+300
        await bot.voice_choose(u,c,"en")
        self.assertNotIn("font_until",c.user_data)
        m.text="Hello"
        with patch.object(bot,"synthesize_voice",return_value=b"OggStest"),patch.object(bot,"listing",AsyncMock()) as listing,patch.object(bot,"sql",return_value=[(True,)]):
            await bot.text_search(u,c)
            listing.assert_not_awaited()
            self.assertNotIn("voice_until",c.user_data)
            m.text="Authorized example"
            await bot.text_search(u,c)
            listing.assert_awaited_once_with(m,c,name="Authorized example")

    async def test_font_choice_clears_voice_mode(self):
        u,c,m=self.context()
        await bot.voice_choose(u,c,"hi")
        await bot.font_begin(u,c)
        self.assertNotIn("voice_until",c.user_data)
        self.assertIn("font_until",c.user_data)

    async def test_cooldown_and_cancel(self):
        u,c,m=self.context()
        c.user_data["voice_last"]=time.monotonic()
        await bot.voice_choose(u,c,"en")
        with patch.object(bot,"synthesize_voice") as synth:
            await bot.voice_result(u,c,"test","en")
            synth.assert_not_called()
        self.assertIn("wait",m.reply_text.await_args.args[0])
        await bot.voice_cancel(u,c)
        self.assertNotIn("voice_until",c.user_data)

    async def test_voice_unavailable_graceful(self):
        u,c,m=self.context()
        with patch.object(bot,"synthesize_voice",side_effect=voice.VoiceError("private")):
            await bot.voice_result(u,c,"hello","en")
        m.reply_voice.assert_not_awaited()
        self.assertIn("unavailable",m.reply_text.await_args.args[0])
