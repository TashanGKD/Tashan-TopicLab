"""Test server-side validation without contacting a provider or using real keys."""
from pathlib import Path
import runpy
import tempfile
import unittest

check = runpy.run_path(str(Path(__file__).with_name("check-sso-mail.py")))["check"]


class MailEnvironmentTests(unittest.TestCase):
    def test_disabled_complete_or_incomplete(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "mail.env"
            check(path)
            origins = "SSO_MAIL_REQUIRED_ORIGINS="
            path.write_text(origins)
            path.chmod(0o600)
            check(path)
            settings = (origins + "https://test.example.org\n"
                        "SSO_MAIL_SENDER=welcome@auth.tashan.ac.cn\n"
                        "SSO_MAIL_PASSWORD=Example000123\n")
            path.write_text(settings)
            with self.assertRaises(SystemExit):
                check(path)
            single = settings + "SSO_MAIL_CODE_SECRET=" + "x" * 48 + "\n"
            both = single + "GAIA_MAIL_SENDER=notice@gaia.tashan.ac.cn\nGAIA_MAIL_PASSWORD=Other00012ABC\n"
            for invalid in (single, both.replace("notice@gaia", "notice@auth"),
                            both.replace("welcome@auth", "welcome@gaia"),
                            both.replace("Other00012ABC", "Example000123"),
                            single.replace("https://test.example.org", "")):
                path.write_text(invalid)
                with self.assertRaises(SystemExit):
                    check(path)
            path.write_text(both)
            check(path)
            path.chmod(0o644)
            with self.assertRaises(SystemExit):
                check(path)


if __name__ == "__main__":
    unittest.main()
