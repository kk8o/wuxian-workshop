"""设置 · 实验室: the lab modules of the game's WuxianKit on the 设置 page, read only. The panel lists what /api/lab
answers (module, status, version, 已开启 / 未开启, 重载后关闭 for one that goes at the next reload) and says that they are
switched in the game; an empty-state line stands in for the list (not linked, a WuxianKit without a lab, not read yet);
nothing on the page asks for a change. A local extension that declares a module the game does not give says so in its
detail (lxLab), and a summary lists the modules where what it needs is. app.js run under Node (skipped without it);
index.html and the fake daemon read as they are."""
import json
import re
import shutil
import subprocess
import unittest

from starlette.testclient import TestClient

from tests.ui.test_fake_api import AUTH, F
from tests.ui.test_versions import STUBS
from wuxianworkshop.ui import STATIC_DIR

NODE = shutil.which("node")

HARNESS = r"""
const st = appState();
const calls = [];
let answer = null, fail = null;
st.api = async (path, opts) => { calls.push([path, opts ? (opts.method || (opts.body ? 'POST' : 'GET')) : 'GET']); if (fail) throw new Error(fail); return answer; };
st.runDoctor = () => {}; st.loadAddons = () => {}; st.loadExtensions = () => {}; st.loadAccess = () => {}; st.loadLocal = () => {};
st.scrollLogs = () => {}; st.docsInit = () => {}; st.startInit = () => {}; st.loadConnect = () => {};
const mod = (id, more) => Object.assign({ id, version: 1, status: '试验', title: id === 'state' ? '状态树' : '状态机', why: '为什么',
  users: ['界面指引'], decide_by: '0.11', on: false, pending_off: false, needs: [] }, more);
const panel = () => ({ rows: st.labRows, empty: st.labEmpty, note: st.labNote });
const out = {};
(async () => {
  out.before = panel();                                  // nothing asked yet: no list, no line
  answer = { state: 'ok', source: 'game', at: 1, error: null,
             modules: [mod('state', { on: true }), mod('sm', { needs: ['state'] }), mod('going', { on: true, pending_off: true, status: '候选', version: 3, title: '' })] };
  st.go('settings');                                     // opening the page reads it
  await new Promise((r) => setImmediate(r));
  out.opened = calls.splice(0);
  out.listed = panel();
  LANG = 'en';
  out.english = panel();
  LANG = 'zh-CN';
  answer = Object.assign({}, answer, { source: 'cache' });
  await st.loadLab();
  out.cached = { note: st.labNote, calls: calls.splice(0) };
  await st.loadLab(true);                                // 刷新: the game is asked
  out.refreshed = calls.splice(0);
  for (const state of ['ok', 'unread', 'error', 'unsupported', 'no_kit', 'offline', 'later']) {
    answer = { state, modules: state === 'ok' ? [] : null, source: null, at: null, error: null };
    await st.loadLab();
    out['empty_' + state] = panel();
  }
  answer = { state: 'error', source: 'cache', at: 1, error: 'timeout', modules: [mod('state', { on: true })] };
  await st.loadLab();
  out.failedKept = panel();
  fail = 'HTTP 500';
  await st.loadLab();
  out.error = panel();
  fail = null;
  calls.splice(0);
  st.lab.busy = true;                                    // one at a time
  await st.loadLab(true);
  out.busy = calls.splice(0);
  st.lab.busy = false;
  out.methods = Object.keys(st).filter((k) => /lab/i.test(k)).sort();

  // a local extension's detail: the modules it declares and the game does not give
  const row = (lab_unmet) => ({ id: 'watcher', lab: { state: 1, sm: 1 }, lab_unmet });
  out.lx = {
    none: [st.lxLab(row([])), st.lxLab({ id: 'old' }), st.lxLab(null)],
    off: st.lxLab(row([{ id: 'sm', needs: 1, has: 1, why: 'off' }])),
    two: st.lxLab(row([{ id: 'sm', needs: 1, has: 1, why: 'off' }, { id: 'state', needs: 1, has: 1, why: 'off' }])),
    old: st.lxLab(row([{ id: 'state', needs: 2, has: 1, why: 'old' }])),
    absent: st.lxLab(row([{ id: 'plan', needs: 1, has: null, why: 'absent' }])),
    mixed: st.lxLab(row([{ id: 'plan', needs: 1, has: null, why: 'absent' }, { id: 'sm', needs: 1, has: 1, why: 'off' }, null])),
  };
  LANG = 'en';
  out.lxEnglish = st.lxLab(row([{ id: 'sm', needs: 1, has: 1, why: 'off' }]));
  LANG = 'zh-CN';
  const sum = (s) => st.lxSumRows(s).filter((x) => x.id === 'lab');
  out.sum = {
    none: sum({ lab: {}, game: [{ folder: 'A', lab: {} }] }),
    both: sum({ lab: { state: 1, sm: 2 }, game: [{ folder: 'A', lab: { sm: 2, plan: 1 } }] }),
    older: sum({ game: [{ folder: 'A' }] }),
  };
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "node is not installed")
class Panel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = "\n".join((STATIC_DIR / n).read_text(encoding="utf-8") for n in ("i18n.js", "app.js"))
        r = subprocess.run([NODE, "-"], input=STUBS + src + "\n;" + HARNESS, capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        if r.returncode:
            raise AssertionError(r.stderr[-3000:])
        cls.out = json.loads(r.stdout)

    def test_opening_the_page_reads_it(self):
        self.assertEqual(self.out["before"], {"rows": [], "empty": "", "note": ""})
        self.assertEqual(self.out["opened"], [["/api/lab", "GET"]])

    def test_the_modules_as_listed(self):
        rows = self.out["listed"]["rows"]
        self.assertEqual(rows, [
            {"id": "state", "title": "状态树", "why": "为什么", "meta": "试验 · 第 1 版", "cls": "ok", "text": "已开启"},
            {"id": "sm", "title": "状态机", "why": "为什么", "meta": "试验 · 第 1 版", "cls": "off", "text": "未开启"},
            {"id": "going", "title": "", "why": "为什么", "meta": "候选 · 第 3 版", "cls": "warn", "text": "重载后关闭"}])
        self.assertEqual((self.out["listed"]["empty"], self.out["listed"]["note"]), ("", ""))
        english = self.out["english"]["rows"]
        self.assertEqual([(m["meta"], m["text"]) for m in english],
                         [("Trial · v1", "On"), ("Trial · v1", "Off"), ("Candidate · v3", "Off after reload")])

    def test_standing_by_and_refresh(self):
        self.assertEqual(self.out["cached"], {"note": "链路待命，显示上次读取的结果", "calls": [["/api/lab", "GET"]]})
        self.assertEqual(self.out["refreshed"], [["/api/lab?refresh=1", "GET"]])
        self.assertEqual(self.out["busy"], [])

    def test_the_line_in_place_of_the_list(self):
        said = {k[6:]: v["empty"] for k, v in self.out.items() if k.startswith("empty_")}
        self.assertEqual(said, {"ok": "暂无模块", "unread": "尚未读取", "error": "读取失败，请稍后重试",
                                "unsupported": "游戏中的扩展框架不含实验室", "no_kit": "未检测到扩展框架",
                                "offline": "游戏未连接", "later": ""})
        self.assertTrue(all(not v["rows"] and not v["note"] for k, v in self.out.items() if k.startswith("empty_")))
        kept = self.out["failedKept"]
        self.assertEqual((len(kept["rows"]), kept["empty"], kept["note"]), (1, "", "读取失败，显示上次读取的结果"))
        self.assertEqual(self.out["error"]["empty"], "读取实验室失败：HTTP 500")
        self.assertEqual(self.out["error"]["note"], "")

    def test_the_page_has_nothing_that_changes_a_switch(self):
        """the component's lab members are the reader and what it shows; every request of it was a GET of /api/lab"""
        self.assertEqual(self.out["methods"], ["lab", "labEmpty", "labName", "labNote", "labRows", "loadLab", "lxLab"])
        js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        self.assertEqual(js.count("api('/api/lab'"), 1)
        self.assertIn("await this.api('/api/lab' + (refresh ? '?refresh=1' : ''));", js)    # no body: a GET

    def test_an_extension_says_what_it_lacks(self):
        lx = self.out["lx"]
        self.assertEqual(lx["none"], ["", "", ""])
        # a module by its title as the lab last read it (state: 状态树), else by its id
        self.assertEqual(lx["off"], "需要实验室模块「sm」，在游戏 /wk 的「实验室」页开启")
        self.assertEqual(lx["two"], "需要实验室模块「sm」、「状态树」，在游戏 /wk 的「实验室」页开启")
        self.assertEqual(lx["old"], "需要实验室模块「状态树」第 2 版（当前第 1 版）")
        self.assertEqual(lx["absent"], "需要实验室模块「plan」（游戏中的扩展框架没有）")
        self.assertEqual(lx["mixed"], "需要实验室模块「sm」，在游戏 /wk 的「实验室」页开启；需要实验室模块「plan」（游戏中的扩展框架没有）")
        self.assertEqual(self.out["lxEnglish"], "Needs the lab module sm: switch it on in the game (/wk, the Lab page)")

    def test_a_summary_lists_them(self):
        s = self.out["sum"]
        self.assertEqual((s["none"], s["older"]), ([], []))
        self.assertEqual(s["both"], [{"id": "lab", "k": "实验室模块", "v": "「sm」、「状态树」、「plan」 · 在游戏 /wk 的「实验室」页开启"}])


class Page(unittest.TestCase):
    def setUp(self):
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        start = html.index("<!-- 设置 -->")
        self.page = html[start:html.index("</section>", start)]
        self.panel = self.page[self.page.index('<div class="panel" id="settings-lab">'):]

    def test_the_panel(self):
        self.assertIn('<div class="panel-head">实验室<div class="spacer"></div>', self.panel)
        self.assertIn('<p class="muted small panel-note">实验室模块只能在游戏 /wk 的「实验室」页开关，此处只读</p>', self.panel)
        self.assertIn('<p class="muted small pad" x-show="labEmpty" x-text="labEmpty"></p>', self.panel)
        self.assertIn('<template x-for="m in labRows" :key="m.id">', self.panel)
        self.assertIn('<span class="pill" :class="m.cls" x-text="m.text"></span>', self.panel)
        self.assertIn('@click="loadLab(true)"', self.panel)

    def test_it_is_read_only(self):
        """no input, no select, no form in it: the one button reads again. It is outside the settings' form, so 保存
        sends nothing of it"""
        for tag in ("<input", "<select", "<textarea", "<form", "hx-post", "x-model", "type=\"checkbox\""):
            self.assertNotIn(tag, self.panel, tag)
        self.assertEqual(re.findall(r'@click="([^"]+)"', self.panel), ["loadLab(true)"])
        form = self.page[self.page.index('<form class="panel" hx-post="/api/settings"'):self.page.index("</form>")]
        for word in ("loadLab", "labRows", 'name="lab'):
            self.assertNotIn(word, form, word)

    def test_the_extension_detail_has_its_line(self):
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('<div class="xp-note" x-show="lxLab(lxCur)" x-text="lxLab(lxCur)"></div>', html)


class FakeDaemon(unittest.TestCase):
    """the fake daemon the page is developed against answers /api/lab in the daemon's shape, and takes no POST"""

    def setUp(self):
        self.fake = F.Fake(token="t0ken", seed=1)
        self.addCleanup(self.fake.close)
        self.addCleanup(F.shutil.rmtree, self.fake.new_addons, True)
        self.client = TestClient(F.create_app(self.fake, ticker=False), base_url="http://127.0.0.1")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_the_shape(self):
        from wuxianworkshop.daemon.lab import STATES
        from wuxianworkshop.local import validate as V
        out = self.client.get("/api/lab", headers=AUTH).json()
        self.assertEqual(set(out), {"state", "modules", "source", "at", "error"})
        self.assertEqual((out["state"], out["source"]), ("ok", "game"))
        self.assertEqual(V.lab_modules(out["modules"]), out["modules"])           # as the daemon keeps a module
        self.assertEqual([(m["id"], m["on"]) for m in out["modules"]], [("state", True), ("sm", False)])
        self.fake.link_state = "offline"
        out = self.client.get("/api/lab", headers=AUTH).json()
        self.assertEqual(out, dict(state="offline", modules=None, source=None, at=None, error=None))
        self.assertIn(out["state"], STATES)
        self.assertEqual(self.client.post("/api/lab", headers=AUTH, json={"id": "sm", "on": True}).status_code, 405)


if __name__ == "__main__":
    unittest.main()
