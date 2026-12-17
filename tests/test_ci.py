import unittest

from tools.ci_tests import required_skips


class ProfileTests(unittest.TestCase):
    def test_missing_runtime_only_fails_profiles_that_require_it(self):
        pdf = (self, "optional PDFium and Pillow unavailable")
        audio = (self, "PyAV and NumPy are optional")
        browser = (self, "requires an explicitly selected local Chromium executable")
        skips = [pdf, audio, browser]
        self.assertEqual(required_skips("core", skips), [])
        self.assertEqual(required_skips("documents", skips), [pdf])
        self.assertEqual(required_skips("all", skips), [pdf, audio])

    def test_unknown_skip_is_never_silently_optional(self):
        skips = [(self, "new failure")]
        for profile in ("core", "documents", "all"):
            self.assertEqual(required_skips(profile, skips), skips)
