import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from masker import MaskStore, find_sensitive, is_ipv6, luhn_valid

# Fake credentials are built by concatenation so secret scanners do not flag
# this file.
FAKE = {
    "aws": "AKIA" + "ABCDEFGHIJKLMNOP",
    "github": "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8",
    "openai": "sk-" + "proj-" + "abcdefghijklmnopqrstuvwx",
    "anthropic": "sk-" + "ant-" + "api03-abcdefghijklmnopqrstuv",
    "stripe": "sk_" + "live_" + "abcdefghijklmnopqrstuvwx",
    "slack": "xox" + "b-1234567890-abcdefghij",
    "google": "AIza" + "SyA1234567890abcdefghijklmnopqrstuv",
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9.eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop",
    "pem_begin": "-----BEGIN RSA " + "PRIVATE KEY-----",
    "pem_end": "-----END RSA " + "PRIVATE KEY-----",
}


def found(text, terms=()):
    return [(kind, value) for kind, _, _, value in find_sensitive(text, terms)]


class Detectors(unittest.TestCase):
    def test_vendor_credentials(self):
        self.assertEqual(found("aws " + FAKE["aws"]), [("AWS_KEY", FAKE["aws"])])
        self.assertEqual(found("token " + FAKE["github"]), [("GITHUB_TOKEN", FAKE["github"])])
        self.assertEqual(found(FAKE["openai"]), [("API_KEY", FAKE["openai"])])
        self.assertEqual(found(FAKE["anthropic"]), [("ANTHROPIC_KEY", FAKE["anthropic"])])
        self.assertEqual(found(FAKE["stripe"]), [("STRIPE_KEY", FAKE["stripe"])])
        self.assertEqual(found(FAKE["slack"]), [("SLACK_TOKEN", FAKE["slack"])])
        self.assertEqual(found(FAKE["google"]), [("GOOGLE_KEY", FAKE["google"])])
        self.assertEqual(found("jwt=" + FAKE["jwt"]), [("JWT", FAKE["jwt"])])

    def test_private_keys_including_keys_cut_off_before_the_end_line(self):
        key = "%s\nMIIEowIBAAKCAQEA\n%s" % (FAKE["pem_begin"], FAKE["pem_end"])
        self.assertEqual(found("before\n%s\nafter" % key), [("PRIVATE_KEY", key)])
        partial = "%s\nMIIEowIBAAKCAQEA\n" % FAKE["pem_begin"]
        self.assertEqual(found(partial), [("PRIVATE_KEY", partial)])

    def test_only_the_secret_part_of_urls_headers_and_assignments_is_masked(self):
        self.assertEqual(found("postgres://admin:s3cr3t!@db.example.com:5432/app"), [("PASSWORD", "s3cr3t!")])
        self.assertEqual(found("Authorization: Bearer abcdefghijklmnop1234"), [("TOKEN", "abcdefghijklmnop1234")])
        self.assertEqual(found("DB_PASSWORD=hunter22"), [("SECRET", "hunter22")])
        self.assertEqual(found('{"api_key": "abc123xyz"}'), [("SECRET", "abc123xyz")])
        self.assertEqual(found("client_secret = 'x9'"), [("SECRET", "x9")])
        self.assertEqual(found('password: "correct horse battery"'), [("SECRET", "correct horse battery")])

    def test_a_specific_credential_wins_over_the_generic_assignment_rule(self):
        self.assertEqual(found("OPENAI_API_KEY=" + FAKE["openai"]), [("API_KEY", FAKE["openai"])])

    def test_names_that_only_contain_a_keyword_are_not_secrets(self):
        self.assertEqual(found("max_tokens: 4096"), [])
        self.assertEqual(found("tokenizer = bert-base"), [])
        self.assertEqual(found("author: Jane Doe"), [])

    def test_personal_information(self):
        self.assertEqual(found("mail jane.doe+ai@example.co.uk now"), [("EMAIL", "jane.doe+ai@example.co.uk")])
        self.assertEqual(found("card 4111 1111 1111 1111"), [("CARD", "4111 1111 1111 1111")])
        self.assertEqual(found("card 4111 1111 1111 1112"), [])
        self.assertEqual(found("ssn 123-45-6789"), [("SSN", "123-45-6789")])
        self.assertEqual(found("call +1 (555) 123-4567"), [("PHONE", "+1 (555) 123-4567")])
        self.assertEqual(found("call +44 20 7946 0958"), [("PHONE", "+44 20 7946 0958")])
        self.assertEqual(found("call 555-123-4567"), [("PHONE", "555-123-4567")])
        self.assertEqual(found("released 2026-12-29"), [])

    def test_network_details(self):
        self.assertEqual(found("host 192.168.1.10."), [("IP", "192.168.1.10")])
        self.assertEqual(found("local 127.0.0.1 and version 1.2.3.4.5"), [])
        self.assertEqual(found("addr 2001:db8::8a2e:370:7334/64"), [("IP", "2001:db8::8a2e:370:7334")])
        self.assertEqual(found("at 10:30:00 with ::1 and std::vector"), [])
        self.assertEqual(found("mac 00:1A:2B:3C:4D:5E"), [("MAC", "00:1A:2B:3C:4D:5E")])
        self.assertEqual(found("ssh db01.prod.internal"), [("HOST", "db01.prod.internal")])
        self.assertEqual(found("ssh my_db.prod.internal"), [("HOST", "my_db.prod.internal")])
        self.assertEqual(found("edit settings.local.json"), [])

    def test_non_ascii_text_around_values(self):
        self.assertEqual(found("Contact: jane@example.com, téléphone"), [("EMAIL", "jane@example.com")])
        self.assertEqual(found("سرور 10.0.0.5 است"), [("IP", "10.0.0.5")])

    def test_custom_terms_match_whole_words_ignoring_case(self):
        self.assertEqual(found("Acme ships ACME-cloud, not Acmeville", ["acme"]), [("TERM", "Acme"), ("TERM", "ACME")])
        self.assertEqual(
            found("Project Blue Falcon (c++)", ["blue falcon", "c++"]), [("TERM", "Blue Falcon"), ("TERM", "c++")]
        )
        self.assertEqual(found("Café Acme and Acmeé", ["acme"]), [("TERM", "Acme")])

    def test_an_email_or_host_containing_a_custom_term_is_masked_as_a_whole(self):
        self.assertEqual(found("ops@acme.internal", ["acme"]), [("EMAIL", "ops@acme.internal")])
        self.assertEqual(found("ssh db.acme.internal", ["acme"]), [("HOST", "db.acme.internal")])

    def test_existing_placeholders_are_never_matched_again(self):
        self.assertEqual(found("password = [SECRET_1] and [EMAIL_2]"), [])

    def test_long_runs_of_pattern_characters_are_scanned_in_linear_time(self):
        for unit in ["a.", "Ab+9-.", "a", "1 ", "1:", "a@", "+1 ", "[A", "eyJ", "sk-"]:
            text = unit * (200_000 // len(unit))
            start = time.perf_counter()
            find_sensitive(text, ["acme"])
            elapsed = time.perf_counter() - start
            self.assertLess(elapsed, 5, "%r run took %.1f s" % (unit, elapsed))

    def test_helpers(self):
        self.assertTrue(luhn_valid("4012888888881881"))
        self.assertFalse(luhn_valid("4012888888881882"))
        self.assertTrue(is_ipv6("fe80::1ff:fe23:4567:890a"))
        self.assertTrue(is_ipv6("1:2:3:4:5:6:7:8"))
        self.assertFalse(is_ipv6("1:2:3"))
        self.assertFalse(is_ipv6("::"))


class Store(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "klippo-masks.json"

    def tearDown(self):
        self.folder.cleanup()

    def test_masks_and_restores(self):
        text = "key %s, mail jane@example.com and again jane@example.com" % FAKE["aws"]
        masked, kinds = MaskStore(self.path).mask(text)
        self.assertEqual(masked, "key [AWS_KEY_1], mail [EMAIL_1] and again [EMAIL_1]")
        self.assertEqual(kinds, ["AWS_KEY", "EMAIL", "EMAIL"])
        # A later run, such as the restore shortcut, reads the saved mapping.
        restored, count = MaskStore(self.path).restore("Use [AWS_KEY_1] for [EMAIL_1]; [EMAIL_9] is unknown.")
        self.assertEqual(restored, "Use %s for jane@example.com; [EMAIL_9] is unknown." % FAKE["aws"])
        self.assertEqual(count, 2)

    def test_numbers_continue_across_runs_and_values_keep_their_placeholder(self):
        MaskStore(self.path).mask("a@example.com")
        masked, _ = MaskStore(self.path).mask("b@example.com and a@example.com")
        self.assertEqual(masked, "[EMAIL_2] and [EMAIL_1]")

    def test_masking_masked_text_changes_nothing(self):
        masked, _ = MaskStore(self.path).mask("DB_PASSWORD=hunter22")
        self.assertEqual(MaskStore(self.path).mask(masked), (masked, []))

    def test_custom_terms(self):
        masked, kinds = MaskStore(self.path).mask("Acme ships soon", ["Acme", " ", ""])
        self.assertEqual((masked, kinds), ("[TERM_1] ships soon", ["TERM"]))

    def test_the_mapping_file_is_readable_only_by_the_user(self):
        MaskStore(self.path).mask("jane@example.com")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertNotIn("klippo-masks.json.tmp", os.listdir(self.folder.name))

    def test_nothing_is_saved_when_nothing_is_masked(self):
        MaskStore(self.path).mask("nothing sensitive here")
        self.assertFalse(self.path.exists())

    def test_a_damaged_mapping_file_starts_a_new_mapping(self):
        self.path.write_text("not json")
        self.assertEqual(MaskStore(self.path).restore("[EMAIL_1]"), ("[EMAIL_1]", 0))

    def test_the_mapping_lives_in_the_runtime_folder_when_there_is_one(self):
        from masker import mapping_path

        previous = os.environ.get("XDG_RUNTIME_DIR")
        try:
            os.environ["XDG_RUNTIME_DIR"] = self.folder.name
            self.assertEqual(mapping_path(), self.path)
            del os.environ["XDG_RUNTIME_DIR"]
            self.assertEqual(mapping_path().parent, Path(tempfile.gettempdir()))
        finally:
            if previous is not None:
                os.environ["XDG_RUNTIME_DIR"] = previous


if __name__ == "__main__":
    unittest.main()
