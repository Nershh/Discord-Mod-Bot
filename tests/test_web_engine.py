"""The dashboard's plain parts: passwords, sessions, the lock-out, safe HTML and form reading."""

import unittest

from modbot import web_engine as w


class PasswordTests(unittest.TestCase):
    def test_a_good_password_passes(self):
        self.assertIsNone(w.password_problem("a-long-enough-one"))

    def test_empty_short_and_famous_passwords_are_refused(self):
        self.assertIn("empty", w.password_problem(""))
        self.assertIn("short", w.password_problem("abc123"))
        self.assertIn("well-known", w.password_problem("Password"))
        self.assertIn("well-known", w.password_problem("12345678"))
        self.assertIn("simple", w.password_problem("aaaaaaaaaaaa"))
        self.assertIn("simple", w.password_problem("abababababab"))

    def test_checking_a_password(self):
        self.assertTrue(w.check_password("hunter2hunter2", "hunter2hunter2"))
        self.assertFalse(w.check_password("hunter2hunter3", "hunter2hunter2"))
        self.assertFalse(w.check_password("", "hunter2hunter2"))
        self.assertFalse(w.check_password("anything", ""))  # nothing set means nothing gets in
        self.assertFalse(w.check_password("", ""))
        self.assertTrue(w.check_password("pässwörd-ünï", "pässwörd-ünï"))

    def test_port_is_kept_in_range(self):
        self.assertEqual(w.clamp_port(None), 8080)
        self.assertEqual(w.clamp_port(80), 1024)
        self.assertEqual(w.clamp_port(99999), 65535)
        self.assertEqual(w.clamp_port(9000), 9000)


class HostTests(unittest.TestCase):
    def test_the_ways_people_reach_a_computer_at_home(self):
        for host in ("192.168.1.20:8080", "10.0.0.5", "localhost:8080", "botpi", "botpi:8080", "botpi.local", "botpi.local:8080",
                     "[::1]:8080", "[fe80::1]", "pi.home.arpa", "127.0.0.1:8080"):
            self.assertTrue(w.host_allowed(host), host)

    def test_other_websites_are_refused(self):
        for host in (None, "", "evil.example.com", "evil.com:8080", "botpi.local.evil.com", "my.site.org", "[not-an-address]",
                     "bad host", "a b", ":8080", "local.evil.com"):
            self.assertFalse(w.host_allowed(host), host)


class SessionTests(unittest.TestCase):
    def test_a_new_session_can_be_found_again(self):
        store = w.SessionStore()
        session = store.create(1000)
        self.assertIs(store.get(session.id, 1010), session)
        self.assertNotEqual(session.id, session.csrf)
        self.assertGreater(len(session.id), 30)

    def test_unknown_and_missing_ids_find_nothing(self):
        store = w.SessionStore()
        self.assertIsNone(store.get(None, 0))
        self.assertIsNone(store.get("", 0))
        self.assertIsNone(store.get("nope", 0))

    def test_a_session_ends_after_its_lifetime_and_when_idle(self):
        store = w.SessionStore(lifetime=100, idle=30)
        a = store.create(0)
        self.assertIsNotNone(store.get(a.id, 20))
        self.assertIsNotNone(store.get(a.id, 40))  # used at 20, so still fresh at 40
        self.assertIsNone(store.get(a.id, 80))  # idle for 40 s
        b = store.create(0)
        for t in (25, 50, 75, 95):
            self.assertIsNotNone(store.get(b.id, t))
        self.assertIsNone(store.get(b.id, 101))  # used all the time, but the 100 s are over

    def test_log_out(self):
        store = w.SessionStore()
        session = store.create(0)
        store.drop(session.id)
        self.assertIsNone(store.get(session.id, 1))
        store.drop(None)
        store.drop("nope")

    def test_the_oldest_session_makes_room(self):
        store = w.SessionStore(limit=3)
        sessions = [store.create(i) for i in range(5)]
        self.assertEqual(len(store), 3)
        self.assertIsNone(store.get(sessions[0].id, 10))
        self.assertIsNotNone(store.get(sessions[4].id, 10))

    def test_ids_are_never_repeated(self):
        store = w.SessionStore(limit=1000)
        ids = {store.create(0).id for _ in range(500)}
        self.assertEqual(len(ids), 500)

    def test_flashes_are_shown_once_and_capped(self):
        session = w.SessionStore().create(0)
        for n in range(8):
            session.flash("ok", f"message {n}")
        taken = session.take_flashes()
        self.assertEqual(len(taken), 5)
        self.assertEqual(taken[-1], ("ok", "message 7"))
        self.assertEqual(session.take_flashes(), [])

    def test_csrf_token_check(self):
        session = w.SessionStore().create(0)
        self.assertTrue(w.csrf_ok(session, session.csrf))
        self.assertFalse(w.csrf_ok(session, "wrong"))
        self.assertFalse(w.csrf_ok(session, ""))
        self.assertFalse(w.csrf_ok(session, None))
        self.assertFalse(w.csrf_ok(None, session.csrf))


class LimiterTests(unittest.TestCase):
    def test_five_wrong_passwords_lock_the_address_out(self):
        limiter = w.LoginLimiter()
        for n in range(4):
            limiter.failed("1.2.3.4", n)
            self.assertEqual(limiter.blocked_for("1.2.3.4", n), 0)
        limiter.failed("1.2.3.4", 4)
        self.assertAlmostEqual(limiter.blocked_for("1.2.3.4", 4), 600)
        self.assertAlmostEqual(limiter.blocked_for("1.2.3.4", 304), 300)
        self.assertEqual(limiter.blocked_for("1.2.3.4", 700), 0)  # the lock is over

    def test_other_addresses_are_not_affected(self):
        limiter = w.LoginLimiter()
        for n in range(5):
            limiter.failed("1.2.3.4", n)
        self.assertEqual(limiter.blocked_for("5.6.7.8", 5), 0)

    def test_slow_failures_do_not_add_up(self):
        limiter = w.LoginLimiter()
        for n in range(10):
            limiter.failed("a", n * 400)  # one every 400 s: never five within 600 s
        self.assertEqual(limiter.blocked_for("a", 3700), 0)

    def test_a_right_password_clears_the_count(self):
        limiter = w.LoginLimiter()
        for n in range(4):
            limiter.failed("a", n)
        limiter.succeeded("a")
        limiter.failed("a", 5)
        self.assertEqual(limiter.blocked_for("a", 5), 0)

    def test_the_memory_does_not_grow_for_ever(self):
        limiter = w.LoginLimiter()
        for n in range(900):
            limiter.failed(f"10.0.{n // 250}.{n % 250}", 0)
        limiter.failed("last", 10_000)
        self.assertLess(len(limiter._failures), 600)


class HtmlTests(unittest.TestCase):
    def test_text_is_escaped(self):
        self.assertEqual(w.esc("<script>alert(1)</script>"), "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertEqual(w.esc('a "quoted" & \'single\''), "a &quot;quoted&quot; &amp; &#x27;single&#x27;")
        self.assertEqual(w.esc(None), "")
        self.assertEqual(w.esc(5), "5")

    def test_markup_is_not_escaped_twice(self):
        self.assertEqual(w.esc(w.Markup("<b>x</b>")), "<b>x</b>")

    def test_tag_escapes_content_and_attributes(self):
        out = w.tag("a", "<b>", href='/x"onmouseover="alert(1)', cls="big")
        self.assertEqual(out, '<a href="/x&quot;onmouseover=&quot;alert(1)" class="big">&lt;b&gt;</a>')
        self.assertIsInstance(out, w.Markup)

    def test_tag_nesting_flattening_and_flags(self):
        inner = w.tag("b", "x")
        self.assertEqual(w.tag("p", "a ", inner, [w.tag("i", "y"), "<"]), "<p>a <b>x</b><i>y</i>&lt;</p>")
        self.assertEqual(w.tag("input", type_="checkbox", checked=True, disabled=False, name=None), '<input type="checkbox" checked>')
        self.assertEqual(w.tag("meta", http_equiv="refresh", content="10"), '<meta http-equiv="refresh" content="10">')

    def test_a_bad_attribute_name_is_refused(self):
        with self.assertRaises(ValueError):
            w.tag("div", **{"x onload=alert(1) y": "1"})

    def test_join(self):
        self.assertEqual(w.join(["<", w.Markup("<br>")], ","), "&lt;,<br>")

    def test_discord_markdown_is_made_safe(self):
        out = w.md_inline("Up for **3 h**\nUse `/music` <img src=x onerror=alert(1)>")
        self.assertEqual(out, "Up for <strong>3 h</strong><br>Use <code>/music</code> &lt;img src=x onerror=alert(1)&gt;")
        self.assertEqual(w.md_inline(""), "")

    def test_initials(self):
        self.assertEqual(w.initials("The Cool Server"), "TC")
        self.assertEqual(w.initials("x"), "X")
        self.assertEqual(w.initials("🎮🎮"), "?")
        self.assertEqual(w.initials(""), "?")


class FormTests(unittest.TestCase):
    def test_tick_boxes(self):
        self.assertTrue(w.form_bool({"a": "on"}, "a"))
        self.assertTrue(w.form_bool({"a": "true"}, "a"))
        self.assertFalse(w.form_bool({}, "a"))
        self.assertFalse(w.form_bool({"a": "off"}, "a"))

    def test_whole_numbers(self):
        self.assertEqual(w.form_int({"n": " 7 "}, "n", 1, 10, "N"), 7)
        for bad in ("", "x", "1.5", "0", "11", "-3", "1e3"):
            with self.assertRaises(w.FormError, msg=bad):
                w.form_int({"n": bad}, "n", 1, 10, "N")
        with self.assertRaises(w.FormError):
            w.form_int({}, "n", 1, 10, "N")

    def test_numbers_with_decimals(self):
        self.assertEqual(w.form_float({"n": "1,5"}, "n", 0.1, 10, "N"), 1.5)
        self.assertEqual(w.form_float({"n": "2"}, "n", 0.1, 10, "N"), 2.0)
        for bad in ("", "x", "0", "11", "nan", "inf", "-1"):
            with self.assertRaises(w.FormError, msg=bad):
                w.form_float({"n": bad}, "n", 0.1, 10, "N")

    def test_choices(self):
        self.assertEqual(w.form_choice({"a": "kick"}, "a", ["kick", "ban"], "A"), "kick")
        with self.assertRaises(w.FormError):
            w.form_choice({"a": "nuke"}, "a", ["kick", "ban"], "A")

    def test_channel_and_role_ids(self):
        self.assertEqual(w.form_id({"c": "5"}, "c", [5, 6], "C"), 5)
        self.assertIsNone(w.form_id({"c": ""}, "c", [5], "C"))
        self.assertIsNone(w.form_id({"c": "0"}, "c", [5], "C"))
        self.assertIsNone(w.form_id({}, "c", [5], "C"))
        for bad in ("7", "x", "5.0", "-5"):
            with self.assertRaises(w.FormError, msg=bad):
                w.form_id({"c": bad}, "c", [5, 6], "C")

    def test_several_ids(self):
        self.assertEqual(w.form_multi_ids({"c": "5, 6 5"}, "c", [5, 6, 7], "C"), [5, 6])
        self.assertEqual(w.form_multi_ids({"c": ""}, "c", [5], "C"), [])
        with self.assertRaises(w.FormError):
            w.form_multi_ids({"c": "5,9"}, "c", [5, 6], "C")
        with self.assertRaises(w.FormError):
            w.form_multi_ids({"c": "5,6"}, "c", [5, 6], "C", max_items=1)

    def test_text(self):
        self.assertEqual(w.form_text({"t": "  hi\r\nthere "}, "t", 20, "T"), "hi\nthere")
        with self.assertRaises(w.FormError):
            w.form_text({"t": "x" * 21}, "t", 20, "T")

    def test_lines(self):
        form = {"w": "bad\r\n\r\n  Worse  \nBAD\n"}
        self.assertEqual(w.form_lines(form, "w", 10, 20, "W"), ["bad", "Worse"])
        self.assertEqual(w.form_lines({}, "w", 10, 20, "W"), [])
        with self.assertRaises(w.FormError):
            w.form_lines({"w": "a\nb\nc"}, "w", 2, 20, "W")
        with self.assertRaises(w.FormError):
            w.form_lines({"w": "x" * 30}, "w", 2, 20, "W")


if __name__ == "__main__":
    unittest.main()
