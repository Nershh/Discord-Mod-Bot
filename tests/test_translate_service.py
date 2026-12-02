import asyncio
import unittest

from modbot import translate_service as svc
from modbot.translate_engine import FALLBACK_BYTES, MAX_CHUNKS, TranslateError


def google(text, detected="es"):
    return [[[text, "orig", None, None, 1]], None, detected]


def memory(text, source="es-ES"):
    return {"responseData": {"translatedText": text}, "responseStatus": 200, "matches": [{"source": source}]}


class Net:
    """Answers the two services as a test arranges, and remembers every request."""

    def __init__(self, google_answer=None, memory_answer=None):
        self.google_answer, self.memory_answer, self.calls = google_answer, memory_answer, []

    async def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        answer = self.google_answer if url == svc.GTX_URL else self.memory_answer
        if callable(answer):
            answer = answer(params)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def urls(self):
        return [url for url, _ in self.calls]


class Translating(unittest.IsolatedAsyncioTestCase):
    async def test_google_answers(self):
        net = Net(lambda p: google("Hello"))
        got = await svc.Translator(fetch_json=net).translate("Hola", "en")
        self.assertEqual((got.text, got.detected, got.service, got.cut), ("Hello", "es", svc.GOOGLE, False))
        self.assertEqual(net.calls, [(svc.GTX_URL, {"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": "Hola"})])

    async def test_the_target_language_is_asked_for(self):
        net = Net(lambda p: google("x"))
        await svc.Translator(fetch_json=net).translate("hi", "zh-TW")
        self.assertEqual(net.calls[0][1]["tl"], "zh-TW")

    async def test_the_backup_is_used_when_google_fails(self):
        for failure in (OSError("down"), TranslateError("HTTP 429"), ValueError("bad"), None, [], "junk"):
            net = Net(failure, lambda p: memory("Hello"))
            got = await svc.Translator(fetch_json=net).translate("Hola", "en")
            self.assertEqual((got.text, got.service, got.detected), ("Hello", svc.MYMEMORY, "es"), repr(failure))
            self.assertEqual(net.urls(), [svc.GTX_URL, svc.MYMEMORY_URL], repr(failure))
        self.assertEqual(net.calls[1][1], {"q": "Hola", "langpair": "autodetect|en"})

    async def test_the_backup_is_not_asked_when_google_works(self):
        net = Net(lambda p: google("Hello"), lambda p: AssertionError("should not be asked"))
        await svc.Translator(fetch_json=net).translate("Hola", "en")
        self.assertEqual(net.urls(), [svc.GTX_URL])

    async def test_both_failing_is_one_clear_error(self):
        net = Net(OSError("down"), OSError("also down"))
        with self.assertRaises(TranslateError):
            await svc.Translator(fetch_json=net).translate("Hola", "en")
        self.assertEqual(net.urls(), [svc.GTX_URL, svc.MYMEMORY_URL])

    async def test_google_failing_halfway_restarts_with_the_backup(self):
        text = "Hola amigo. " * 200  # several pieces
        count = 0

        def flaky(params):
            nonlocal count
            count += 1
            if count == 3:
                raise OSError("dropped")
            return google("Hello friend. ")

        net = Net(flaky, lambda p: memory("Hello friend. "))
        got = await svc.Translator(fetch_json=net).translate(text, "en")
        self.assertEqual(got.service, svc.MYMEMORY)

    async def test_a_long_text_goes_in_pieces_and_comes_back_in_order(self):
        text = "\n".join(f"line {i} " + "word " * 30 for i in range(16))
        net = Net(lambda p: google(p["q"].upper()))
        got = await svc.Translator(fetch_json=net).translate(text, "en")
        self.assertGreater(len(net.calls), 1)
        self.assertTrue(all(len(params["q"]) <= 700 for _, params in net.calls))
        self.assertEqual(got.text, text.strip().upper())
        self.assertFalse(got.cut)

    async def test_line_breaks_between_pieces_survive(self):
        text = ("a" * 600 + "\n") * 3 + "end"
        net = Net(lambda p: google(p["q"]))
        got = await svc.Translator(fetch_json=net).translate(text, "en")
        self.assertEqual(got.text, text.strip())

    async def test_only_the_first_pieces_are_translated_and_it_says_so(self):
        text = "word " * 2000
        net = Net(lambda p: google("ok"))
        got = await svc.Translator(fetch_json=net).translate(text, "en")
        self.assertEqual(len(net.calls), MAX_CHUNKS)
        self.assertTrue(got.cut)

    async def test_a_message_that_fits_is_not_marked_cut(self):
        net = Net(lambda p: google("ok"))
        got = await svc.Translator(fetch_json=net).translate("word " * 100, "en")
        self.assertFalse(got.cut)

    async def test_the_backup_uses_short_pieces_even_for_wide_characters(self):
        text = "日本語のテキスト。" * 40
        net = Net(OSError("down"), lambda p: memory("ok"))
        await svc.Translator(fetch_json=net).translate(text, "en")
        backup = [params["q"] for url, params in net.calls if url == svc.MYMEMORY_URL]
        self.assertTrue(backup)
        self.assertTrue(all(len(q.encode("utf-8")) <= FALLBACK_BYTES for q in backup))

    async def test_the_detected_language_is_the_first_one_found(self):
        answers = iter([google("a", "fr"), google("b", "en"), google("c", "en")])
        net = Net(lambda p: next(answers))
        got = await svc.Translator(fetch_json=net).translate("word " * 400, "de")
        self.assertEqual(got.detected, "fr")

    async def test_a_slow_service_is_given_up_on(self):
        async def slow(url, params):
            await asyncio.sleep(0.5)
            return google("too late")

        saved = svc.TOTAL_TIMEOUT
        svc.TOTAL_TIMEOUT = 0.05
        try:
            with self.assertRaises(TranslateError):
                await svc.Translator(fetch_json=slow).translate("Hola", "en")
        finally:
            svc.TOTAL_TIMEOUT = saved

    async def test_only_a_few_requests_run_at_once(self):
        running = peak = 0

        async def fetch(url, params):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return google("ok")

        translator = svc.Translator(fetch_json=fetch)
        await asyncio.gather(*(translator.translate(f"word {i}", "en") for i in range(12)))
        self.assertLessEqual(peak, 4)
        self.assertGreater(peak, 1)

    async def test_closing_without_ever_using_the_network_is_fine(self):
        await svc.Translator().close()


if __name__ == "__main__":
    unittest.main()
