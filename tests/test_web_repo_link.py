"""Every UI page links to the repo with the octocat, as fc-viewer's top bar does."""

import unittest
import uuid

from tests.server_helpers import ServerCase

LINK = ('<a class="gh" href="https://github.com/dvystrcil/orca-config-cloud" target="_blank" '
        'rel="noopener noreferrer"')


class RepoLinkTest(ServerCase, unittest.TestCase):
    def test_every_ui_page_links_to_the_repo(self):
        session = self.login_session()
        pid = str(uuid.uuid4())
        st, _ = self.request("POST", "/api/v1/sync/push", {"id": pid, "name": "My PLA",
                             "content": {"name": "My PLA", "type": "filament", "inherits": ""}}, self.bearer(session))
        self.assertEqual(st, 200)
        for path in ("/", "/?type=machine", f"/preset?id={pid}", f"/preset?id={pid}&tab=history",
                     f"/diff?a=HEAD:{pid}&b=HEAD:{pid}", "/themes", "/no-such-page"):
            _, html = self.request("GET", path, headers=self.basic(), raw=True)
            self.assertIn(LINK, html, path)
            self.assertIn('aria-label="orca-config-cloud source on GitHub"', html, path)
            self.assertIn('title="orca-config-cloud on GitHub"', html, path)
            self.assertIn("github-corners (MIT, Tim Holman)", html, path)
            self.assertEqual(html.count('class="gh"'), 1, path)

    def test_the_octocat_follows_the_theme(self):
        _, html = self.request("GET", "/", headers=self.basic(), raw=True)
        self.assertIn(".gh{display:flex;color:var(--muted)", html)
        self.assertIn(".gh svg{fill:currentColor", html)
        self.assertIn("@keyframes octocat-wave", html)
        self.assertIn("prefers-reduced-motion", html)


if __name__ == "__main__":
    unittest.main()
