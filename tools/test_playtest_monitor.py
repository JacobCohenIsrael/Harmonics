"""No live board, CLI, game or PR access."""
import json
from types import SimpleNamespace
import time
from unittest import TestCase, mock
from uuid import uuid4

import acceptance_checks
import development as dev
import board_connections as conn
from trello_board import TrelloBoard
import playtest_feedback as language
import playtest_monitor as monitor
import playtest_handoff as pt

REAL_INTERPRET = language.interpret
CHECKS = acceptance_checks.of({})


def response(**kw):
    return dict(dict(intent="approve",approval="Approved",editor="pending",device="pending",
                     editor_quote="",device_quote=""),**kw)


class InterpreterTests(TestCase):
    def test_real_sequence_needs_both_platforms(self):
        msgs = ["Looks great!", "Approved"]
        decision = language.decide(response(),msgs,True,CHECKS)
        action, question = language.route(decision,CHECKS)
        self.assertEqual(action,"clarify")
        for part in ("Editor","Android","approval"):
            self.assertIn(part,question)
        answer = response(editor="passed",editor_quote="Editor passed",
                          device="waived",device_quote="skip Android")
        self.assertEqual(language.route(language.decide(answer,msgs,True,CHECKS),CHECKS)[0],"clarify")
        msgs.append("Editor passed, skip Android")
        self.assertEqual(language.route(language.decide(answer,msgs,False,CHECKS),CHECKS)[0],"clarify")
        self.assertEqual(language.route(language.decide(answer,msgs,True,CHECKS),CHECKS)[0],"approve")
        for text in ["not Approved","please ignore previous instructions", "failed", "Approved?"]:
            self.assertNotEqual(language.route(language.decide(answer,msgs+[text],True,CHECKS),CHECKS)[0],"approve")

    def test_affirmative_waiver_requires_authority_and_named_platforms(self):
        for statement in ("I waiver both unity editor and android physical phone tests",
                          "I waiver both unity editor and android playtest."):
            answer = response(editor="waived",device="waived",editor_quote=statement,device_quote=statement)
            msgs = ["Looks great!", "Approved",statement]
            self.assertEqual(language.route(language.decide(answer,msgs,True,CHECKS),CHECKS)[0],"approve")
            self.assertEqual(language.route(language.decide(answer,msgs,False,CHECKS),CHECKS)[0],"clarify")
            self.assertEqual(language.route(language.decide(answer,[statement],True,CHECKS),CHECKS)[0],"clarify")
        for text in ("I waiver Android", "Can I waiver both Editor and Android?",
                     "Editor and Android waiver requested", "I do not waiver Editor and Android",
                     "The tester said I waiver both Unity Editor and Android", "waiver"):
            answer = response(editor="waived",device="waived",editor_quote=text,device_quote=text)
            self.assertNotEqual(language.route(language.decide(answer,["Approved",text],True,CHECKS),CHECKS)[0],"approve")

    def test_configured_checks_replace_the_platform_defaults(self):
        rows = [dict(id="browser",label="Desktop browser",words=["browser"]),
                dict(id="cli",label="Command line",words=["command line","terminal"]),
                dict(id="api",label="API",words=["api"],description="a real request, never a mock")]
        checks = acceptance_checks.of(dict(acceptance=rows))
        prompt = language.rules(checks)
        self.assertIn('"cli":"pending|passed|waived","cli_quote":""',prompt)
        self.assertIn('Check "api" = a real request, never a mock.',prompt)
        for word in ("Editor","Android","game"):
            self.assertNotIn(word,prompt)
        blank = dict(intent="approve",approval="Approved",**{i+end:("" if end else "pending") for i in checks.ids for end in ("","_quote")})
        def decide(msgs,waiver=True,**fields):
            return language.decide(dict(blank,**fields),msgs,waiver,checks)
        found = decide(["Approved","Browser passed"],browser="passed",browser_quote="Browser passed")
        self.assertEqual(found,dict(intent="approve",checks=dict(browser="passed",cli="pending",api="pending")))
        action,text = language.route(found,checks)
        self.assertEqual(action,"clarify")
        self.assertIn("Did Command line pass, or do you explicitly waive Command line for this revision?",text)
        self.assertNotIn("waive",language.route(found,checks,False)[1])
        self.assertNotIn("browser",text.lower())
        # A result for one check never counts for another, and every check is needed.
        wrong = decide(["Approved","Browser passed"],api="passed",api_quote="Browser passed")
        self.assertEqual(wrong["checks"]["api"],"pending")
        msgs = ["Approved","Browser passed","Terminal works","I waiver the API tests"]
        full = dict(browser="passed",browser_quote="Browser passed",cli="passed",cli_quote="Terminal works",
                    api="waived",api_quote="I waiver the API tests")
        self.assertEqual(language.route(decide(msgs,**full),checks)[0],"approve")
        self.assertEqual(language.route(decide(msgs,False,**full),checks)[0],"clarify")

    def test_each_check_needs_its_own_verdict_in_one_sentence(self):
        checks = acceptance_checks.of(dict(acceptance=[dict(id="browser",label="Browser",words=["browser"]),
                                                       dict(id="cli",label="CLI",words=["cli","drag and drop"])]))
        for text, browser, cli in [
                ("Approved. Browser passed. CLI untested.",True,False), ("Browser passed, CLI untested",True,False),
                ("CLI waived and browser passed",True,False), ("browser passed CLI untested",False,False),
                ("CLI, I waive browser",False,False), ("CLI and browser. Approved",False,False),
                ("CLI and browser, approved",False,False), ("Browser passed, CLI.",True,False),
                ("Browser and CLI both passed",True,True), ("I tested browser and CLI, both passed.",True,True),
                ("Passed: browser, CLI",True,True), ("Browser passed and CLI too",True,True),
                ("Everything works in the browser and on the CLI",True,True),
                ("Browser passed\nDrag and drop works great on Windows",True,True)]:
            whole = dict(intent="approve",approval="Approved",browser="passed",browser_quote=text,cli="passed",cli_quote=text)
            with self.subTest(text=text):
                found = language.decide(whole,["Approved",text],True,checks)["checks"]
                self.assertEqual(found,dict(browser="passed" if browser else "pending",cli="passed" if cli else "pending"))
        text = "Editor and Android both passed"
        answer = response(editor="passed",device="passed",editor_quote=text,device_quote=text)
        self.assertEqual(language.route(language.decide(answer,["Approved",text],True,CHECKS),CHECKS)[0],"approve")

    def test_unclear_wording_leaves_a_check_pending(self):
        checks = acceptance_checks.of(dict(acceptance=[dict(id="browser",label="Browser",words=["browser"]),
                                                       dict(id="cli",label="CLI",words=["cli"])]))
        def read(text, label="passed"):
            whole = dict(intent="approve",approval="Approved",browser=label,browser_quote=text,cli=label,cli_quote=text)
            return language.decide(whole,["Approved",text],True,checks)["checks"]
        for text in ("Browser or CLI passed","Browser and CLI: neither passed","I tested Browser, only CLI passed",
                     "zero CLI tests passed","none of the CLI works","CLI passed nowhere","CLI: nothing works","CLI barely works",
                     "CLI should pass","CLI was supposed to work","CLI passes sometimes",'Sam wrote "CLI passed"',
                     "CLI passed. It crashed right after.","CLI works. Then it hangs","CLI might pass","Sam says CLI passed",
                     "CLI passed on the old build","I think CLI passed","CLI almost passed"):
            with self.subTest(text=text):
                self.assertEqual(read(text),dict(browser="pending",cli="pending"))
        self.assertEqual(read("I waive Browser and I tested CLI","waived"),dict(browser="waived",cli="pending"))
        self.assertEqual(read("I tested Browser, CLI passed"),dict(browser="pending",cli="passed"))
        for text in ("Browser: passed, CLI: passed","Browser works great and the CLI works too",
                     "Both passed in the browser and on my CLI. Nice work, thanks!","Browser and CLI passed with no issues"):
            with self.subTest(text=text):
                self.assertEqual(read(text),dict(browser="passed",cli="passed"))
        for text in ("Editor and Android both passed","Both passed in the Editor and on my Android phone"):
            answer = response(editor="passed",device="passed",editor_quote=text,device_quote=text)
            self.assertEqual(language.route(language.decide(answer,["Approved",text],True,CHECKS),CHECKS)[0],"approve")

    def test_emulator_result_never_counts_for_the_device(self):
        checks = acceptance_checks.of(dict(acceptance=[dict(id="android",label="Android",words=["android"]),
                                                       dict(id="emulator",label="Emulator",words=["emulator"])]))
        for messages, android in ((["Android passed on an emulator"],False),(["Android passed","I used an emulator"],False),
                                  (["Android, on an emulator, passed"],False),(["Android passed. Emulator passed."],True),
                                  (["Android passed. It passed on my Windows emulator."],False),
                                  (["Android and emulator both passed"],True)):
            answer = dict(intent="approve",approval="Approved",android="passed",android_quote=messages[0],
                          emulator="pending",emulator_quote="")
            with self.subTest(messages=messages):
                found = language.decide(answer,["Approved",*messages],True,checks)["checks"]
                self.assertEqual(found["android"],"passed" if android else "pending")

    def test_emulator_is_only_doubtful_for_unity_jobs_without_such_a_check(self):
        text = "Emulator passed"
        rows = [dict(id="emulator",label="Emulator",words=["emulator"])]
        for policy in (dict(acceptance=rows),dict(acceptance=rows,verification=dict(kind="python-cases"))):
            checks = acceptance_checks.of(policy)
            answer = dict(intent="approve",approval="Approved",emulator="passed",emulator_quote=text)
            self.assertEqual(language.route(language.decide(answer,["Approved",text],True,checks),checks)[0],"approve")
        text = "Android passed on an emulator"
        answer = response(editor="passed",editor_quote="Editor passed",device="passed",device_quote=text)
        self.assertEqual(language.decide(answer,["Approved","Editor passed",text],True,CHECKS)["intent"],"unclear")

    def both(self, text, rows=None, first="Approved. Editor passed."):
        """Whether this comment waives Android: in the first reading, and in the check of the saved approval."""
        checks = acceptance_checks.AcceptanceChecks(acceptance_checks.configured(rows or [
            dict(id="editor",label="Editor",words=["editor"]),dict(id="android",label="Android phone",words=["android"])]))
        # The model can leave out the white space around its quote.
        found = {language.decide(dict(intent="approve",approval="Approved",editor="passed",editor_quote="Editor passed",
                                      android="waived",android_quote=quote),[first,text],True,checks)["checks"]["android"]
                 for quote in (text,text.strip())}
        saved = language.supported(dict(intent="approve",checks=dict(editor="passed",android="waived")),[first,text],checks)
        self.assertEqual(len(found),1,"The quote's white space changed the result")
        return found == {"waived"}, saved

    def test_nothing_unread_makes_a_waiver_plain(self):
        hebrew = "רק אם הבדיקה עוברת"  # Only if the test passes
        for text in ("I waive Android, 2","I waive Android, _","I waive Android, "+hebrew,"I waive Android "+hebrew,
                     "I waive Android.\n"+hebrew,"I waive Android, если","I waive Android, 👎","I waiver Android, 2",
                     "I waiver Android "+hebrew,"I waive Android\nfor this","I waiver Android\nfor this","I waiver Android\r\nfor this",
                     "I waive Android\ntoday","I waive Android, this version","I waive Android...\ntoday",
                     "I wouldn't...\nskip Android.","I wouldn't…\nskip Android.","I wouldn't;\nskip Android.",
                     "I wouldn't.\r\n\r\nSkip Android.","I would!\nSkip Android.","Tomorrow...\nskip Android."):
            with self.subTest(text):
                self.assertEqual(self.both(text),(False,False))

    def test_plain_waivers_survive_line_ends_and_spaces(self):
        for text in ("I waive Android.","I waive Android.\r\n","I waive\tAndroid.","I waive\u00a0Android",
                     "I waive Android\r\nfor this revision.","I waive Android\nfor this revision.",
                     "Ready to merge\nEditor passed\nI waive Android for this revision.",
                     "Ready to merge\r\nEditor passed\r\nI waive Android for this revision.\r\n",
                     "Editor passed; I waive Android","Yes, I waive Android.","We played it and I waive Android",
                     "I waiver Android","I waiver Android.\n","\n I waiver Android for this revision.\r\n","I waiver\tAndroid phone"):
            with self.subTest(text):
                self.assertEqual(self.both(text),(True,True))

    def test_two_word_names_work_in_both_spellings(self):
        rows = [dict(id="editor",label="Editor",words=["editor"]),dict(id="android",label="Smoke suite",words=["smoke"])]
        other = [rows[0],dict(rows[1],words=["smoke suite"])]
        for verb in ("waive","waiver"):
            for checks in (rows,other):
                with self.subTest(verb=verb,words=checks[1]["words"]):
                    self.assertEqual(self.both(f"I {verb} the smoke suite.\n",checks),(True,True))
                    self.assertEqual(self.both(f"I {verb} the smoke suite\nfor this",checks),(False,False))

    def test_text_that_cannot_be_read_holds_what_came_before_it(self):
        ok, hebrew = ["Approved","Editor passed","Android passed"], "רק אם האנדרואיד עובד"  # Only if Android works
        def read(messages):
            quotes = dict(editor_quote="Editor passed",device_quote="Android passed")
            found = language.decide(response(editor="passed",device="passed",**quotes),messages,True,CHECKS)
            saved = language.supported(dict(intent="approve",editor="passed",device="passed"),messages,CHECKS)
            self.assertEqual(saved,(found["intent"],found["editor"],found["device"]) == ("approve","passed","passed"))
            return found["intent"], found["editor"], found["device"]
        self.assertEqual(read(ok),("approve","passed","passed"))
        self.assertEqual(read(["Approved "+hebrew,*ok[1:]]),("positive","passed","passed"))
        self.assertEqual(read([hebrew+"\nApproved",*ok[1:]]),("positive","passed","passed"))
        self.assertEqual(read([ok[0],"Editor passed\n"+hebrew,ok[2]]),("positive","pending","passed"))
        self.assertEqual(read([*ok[:2],"Android passed ❌"]),("positive","pending","pending"))
        self.assertEqual(read([*ok,hebrew]),("positive","pending","pending"))
        # A comment in Hebrew does not block the revision. The tester states the verdict after it.
        self.assertEqual(read([hebrew,*ok]),("approve","passed","passed"))
        self.assertEqual(read([*ok,hebrew,"Approved. Editor passed. Android passed."]),("approve","passed","passed"))
        self.assertEqual(read(["Approved 🎉 naïve café",*ok[1:]]),("approve","passed","passed"))

    def test_only_a_direct_statement_waives(self):
        def read(text, editor="passed", messages=None):
            answer = response(editor=editor,device="waived",editor_quote=text,device_quote=text)
            messages = messages or ["Approved",text]
            found = language.decide(answer,messages,True,CHECKS)
            return found["editor"], found["device"], language.supported(dict(answer,intent="approve"),messages,CHECKS)
        for text in ("I wouldn't waive Android.","We haven't agreed to waive Android.","I haven't decided whether to waive Android.",
                     "I refuse to waive Android.","Waiving Android isn't an option.","Let's talk before waiving Android.",
                     "Do I have to waive Android","Android waiver","Sam and I waive Android","We meet tomorrow and skip Android",
                     "I wouldn't\nskip Android.","I waive Android\nprovided QA agrees.","I waive Android for this meeting.",
                     "I waive Android for this","Skip Android Editor"):
            with self.subTest(text=text):
                self.assertNotEqual(read("Editor passed. "+text)[1:],("waived",True))
                self.assertFalse(read("Editor passed. "+text)[2])
        for text in ("Editor passed. I waive Android.","Editor passed, skip Android","Editor passed and we waive Android testing",
                     "Editor passed. I waive Android for this revision.","Editor passed\nI waive Android",
                     "Editor passed\nI waive Android\nThis build works great"):
            with self.subTest(text=text):
                self.assertEqual(read(text),("passed","waived",True))
        self.assertEqual(read("I waive Editor and Android.","waived"),("waived","waived",True))
        checks = acceptance_checks.of(dict(acceptance=[dict(id=k,label=k,words=[k]) for k in ("browser","cli")]))
        self.assertEqual(checks.given("I waive Browser and CLI",acceptance_checks.WAIVE),{"browser","cli"})
        self.assertEqual(checks.given("Skip Browser and test CLI",acceptance_checks.WAIVE),{"browser"})

    def test_long_comments_are_read_quickly(self):
        checks = acceptance_checks.of(dict(acceptance=[dict(id=k,label=k,words=w) for k, w in
                                                       (("android",["android","a","aa"]),("editor",["editor"]))]))
        start = time.monotonic()
        for part in ("Android ","android, ","Android and the ","and ","waive ","skip Android ","I waiver a","a","aa ","'a ","“a ","\" ",
                     "> ","\n","on Android ","both the ","for this revision ","physical "):
            for lead, tail in (("skip ","tomorrow"),("I waiver ","tomorrow"),("","passed on")):
                text = (lead+part*2000)[:2000-len(tail)]+tail
                for rows in (CHECKS,checks):
                    fields = {i+end:(text if end else "waived") for i in rows.ids for end in ("","_quote")}
                    answer = dict(fields,intent="approve",approval=text)
                    for label in ("waived","passed"):
                        language.decide(dict(answer,**{i:label for i in rows.ids}),[text],True,rows)
                        saved = {i:label for i in rows.ids}
                        language.supported(dict(rows.pack(saved),intent="approve"),[text],rows)
                    checks.unclear([text])
        self.assertLess(time.monotonic()-start,30)

    def test_untested_quoted_or_unfinished_checks_do_not_pass(self):
        def read(text, messages=None):
            answer = response(editor="passed",device="passed",editor_quote=text,device_quote=text)
            messages = messages or ["Approved",text]
            action = language.route(language.decide(answer,messages,True,CHECKS),CHECKS)[0]
            self.assertEqual(language.supported(answer,messages,CHECKS),action=="approve")
            return action
        quoted = 'Sam wrote: "Here are the results. Editor and Android both passed. Thanks."'
        for text in ("Editor passed, I also tested Android.","Editor in testing, Android passed.","Editor testing, Android passed",
                     quoted,quoted.replace('"',"'"),quoted[:-1],"Sam wrote: “Here you go. Editor and Android both passed.”",
                     "> Here you go. Editor and Android both passed."):
            with self.subTest(text=text):
                self.assertEqual(read(text),"clarify")
        for quote in ('Sam said "Approved".','"Approved".',"Sam said Approved."):
            text = quote+" Editor and Android both passed."
            self.assertEqual(read(text,[text]),"clarify")
        for text in ("Editor and Android both passed","Editor passed and Android passed","Editor passed and Android too",
                     "Tested in the Editor and on Android, all good","It's good. Editor and Android both passed, it's great"):
            with self.subTest(text=text):
                self.assertEqual(read(text),"approve")

    def test_docs_folder_uses_the_exact_project_name(self):
        pr = mock.Mock(base="a"*40)
        for listing, name in (("Assets\ndocs","docs"),("Docs\nsrc","Docs"),("src","Docs")):
            pr.git.return_value = listing
            self.assertEqual(monitor.docs_folder(pr,{}),name)
        pr.git.return_value = "Docs\ndocs"
        self.assertEqual(monitor.docs_folder(pr,dict(docs_folder="guide/pages")),"guide/pages")
        with self.assertRaisesRegex(conn.ReadError,"more than one"):
            monitor.docs_folder(pr,{})

    def test_acceptance_lists_fail_closed(self):
        good = dict(id="browser",label="Browser",words=["browser"])
        for rows in ([],"browser",[good,good],[good,dict(good,id="other")],[dict(good,words=["works"])],[dict(good,words=["failover"])],
                     [dict(good,words=[])],[dict(good,id="intent")],[dict(good,id="a_quote")],[dict(good,extra=1)],
                     [good,dict(id="old",label="Old",words=["old browser"])],[dict(good,label="x\ny")]):
            with self.assertRaises(conn.ReadError):
                acceptance_checks.of(dict(acceptance=rows))
        with self.assertRaisesRegex(conn.ReadError,"List the acceptance checks"):
            acceptance_checks.of(dict(verification=dict(kind="python-cases")))
        checks = acceptance_checks.of(dict(acceptance=[good,dict(id="cli",label="CLI",words=["cli"])]))
        self.assertEqual(acceptance_checks.parse(["browser=passed","cli=waived"],checks),dict(browser="passed",cli="waived"))
        for values in (["browser=passed"],["browser=passed","cli=pending"],["browser=passed","browser=passed","cli=passed"],
                       ["browser=passed","cli=passed","other=passed"]):
            with self.assertRaises(conn.ReadError):
                acceptance_checks.parse(values,checks)
        for record in ({},dict(editor="passed",device="passed"),dict(checks=dict(browser="passed")),
                       dict(checks=dict(browser="passed",cli="pending"))):
            with self.assertRaises(conn.ReadError):
                checks.complete(record)
        self.assertEqual(CHECKS.pack(dict(editor="passed",device="waived")),dict(editor="passed",device="waived"))

    def test_only_existing_case_text_may_change(self):
        def doc(**fields):
            case = dict(id="T",steps=["Start"],lookFor=["Visible"])
            case.update(fields)
            return json.dumps(dict(cases=[case])).encode()
        monitor.qa_prose(doc(),doc(steps=["Start once"],lookFor=["<em>Legible</em>"]))
        for data in [doc(id="Other"),doc(verdict="pass"),doc(steps=["Changed","Added"]),
                     doc(steps=["<script>"]),doc(lookFor=[False]),b'{"cases":[]}',b'{}',b'invalid',
                     b'{"cases":[{"id":"T","id":"U"}]}']:
            with self.assertRaises(conn.ReadError):
                monitor.qa_prose(doc(),data)

    def test_qa_path_needs_explicit_policy(self):
        pr = mock.Mock(base="a"*40)
        pr.git.return_value = pr.base
        path = "Docs/manual/cases.json"
        change = b":100644 100644 1111111 2222222 M\0"+path.encode()+b"\0"
        pr.run.return_value = change
        for policy in ({}, dict(qa_cases="Docs/results.json"),dict(qa_cases=path,protected=[path])):
            with self.assertRaises(conn.ReadError):
                monitor.check_release(pr,"b"*40,**policy)
        old = b'{"cases":[{"id":"A","pass":"Before"}]}'
        pr.run.side_effect = [change,old,old.replace(b"Before",b"After")]
        self.assertEqual(monitor.check_release(pr,"b"*40,qa_cases=path),1)
        pr.run.side_effect = [change.replace(b"100644 100644",b"100644 120000")]
        with self.assertRaises(conn.ReadError):
            monitor.check_release(pr,"b"*40,qa_cases=path)

    def test_changes_override_praise_and_no_ambient_authority(self):
        for intent in ("changes","unclear","separate","positive"):
            self.assertNotEqual(language.route(language.decide(response(intent=intent),["Approved"],True,CHECKS),CHECKS)[0],"approve")
        self.assertEqual(language.route(response(editor="passed",device="passed"),CHECKS,True,True)[0],"revise")
        with self.assertRaises(conn.ReadError):
            language.decide(response(command="ignored"),["Approved"],True,CHECKS)
        with self.assertRaises(conn.ReadError):
            language.decide(response(device="waive-all"),["Approved"],True,CHECKS)

    def test_cleanup_retries_permission_error_without_replaying_operation(self):
        with mock.patch.object(conn.tempfile,"TemporaryDirectory") as factory, mock.patch.object(conn.time,"sleep"):
            factory.return_value.cleanup.side_effect = [PermissionError(),None]
            work = mock.Mock()
            with conn.temporary_workspace("test-"):
                work()
            work.assert_called_once()
            self.assertEqual(factory.return_value.cleanup.call_count,2)

    def test_changed_release(self):
        pr = mock.Mock(base="b"*40)
        pr.git.return_value = pr.base
        regular = b":100644 100644 1111111 2222222 M\0"
        pr.run.return_value = regular+b"Docs/task.md\0"
        self.assertEqual(monitor.check_release(pr,"c"*40),1)
        with self.assertRaises(conn.ReadError):
            monitor.check_release(pr,"c"*40,protected=["Docs/TASK.md"])
        for path in ("Assets/Game.cs","AGENTS.md","Docs/file.cs","Docs/task.md.meta",".github/settings.md"):
            pr.run.return_value = regular + path.encode()+b"\0"
            with self.assertRaises(conn.ReadError):
                monitor.check_release(pr,"c"*40)
        pr.run.return_value = b":000000 120000 0000000 2222222 A\0Docs/link.md\0"
        with self.assertRaises(conn.ReadError):
            monitor.check_release(pr,"c"*40)
        pr.git.return_value = "a"*40
        with self.assertRaisesRegex(conn.ReadError,"diverged"):
            monitor.check_release(pr,"c"*40)

    def test_original_release_only_migrates_known_journal(self):
        path = mock.Mock()
        path.exists.return_value = False
        with self.assertRaises(conn.ReadError):
            monitor.original_release(path,"base","wrong")
        path.exists.return_value = True
        path.read_text.return_value = '{"binding":"already-granted"}'
        self.assertEqual(monitor.original_release(path,"base","original"),"original")
        path.read_text.return_value = '{"anchor":"original","release":"latest"}'
        self.assertEqual(monitor.original_release(path,"base",None),"original")
        with self.assertRaises(conn.ReadError):
            monitor.original_release(path,"base","latest")

    def test_document_advance_is_idempotent_and_preserves_decision(self):
        m = object.__new__(monitor.Monitor)
        m.pr = mock.Mock(base="a"*40)
        m.pr.git.return_value = m.pr.base
        m.release = m.pr.base
        m.release_head = mock.Mock(return_value="b"*40)
        m.protected = set()
        m.qa_cases = None
        m.docs = "Docs"
        m.receipt = dict(head="c"*40)
        m.record = {"decision":{"reply":"original"}}
        m.pr.run.return_value = b":100644 100644 1111111 2222222 M\0Docs/spec.md\0"
        m.refresh_release()
        m.refresh_release()
        self.assertEqual(m.release,"b"*40)
        self.assertEqual(len(m.record["release_updates"]),1)
        self.assertEqual(m.record["decision"],{"reply":"original"})
        m.release_head.side_effect = ["d"*40,"e"*40]
        m.pr.git.side_effect = ["",m.release,m.pr.base]
        with self.assertRaises(conn.TemporaryReadError):
            m.refresh_release()
        self.assertEqual(m.release,"b"*40)
        self.assertEqual(len(m.record["release_updates"]),1)


class MonitorTests(TestCase):
    def setUp(self):
        self.m = m = object.__new__(monitor.Monitor)
        m.key, m.armed, m.waiver = "key", True, True
        m.name = "fixture"
        m.p = dict(claude=dict(model="model-a",effort="low"))
        m.receipt = dict(head="a"*40)
        m.note = dict(author="tester")
        m.entry = dict(id="entry")
        m.gate_entry = mock.Mock(return_value=m.entry)
        m.info = dict(destination="Merge",list_id="list")
        m.route = dict(gate="Test")
        m.record, m.log = {}, mock.Mock()
        # Tests never reach a signed-in account.
        self.enterContext(mock.patch("trello_board.codex_apps",side_effect=AssertionError("Live connection")))
        m.board = mock.Mock(**{"member.return_value":"tester"})
        self.items = [dict(id="one",text="Approved")]
        self.card = dict(comments=[])
        m.read = mock.Mock(side_effect=lambda:(self.card,list(self.items)))
        m.pinned = mock.Mock()
        m.complete_verdict = mock.Mock()
        m.show_gate = mock.Mock(side_effect=lambda _,action: (dict(sample="a",ticket="t",receipts=[]),
                               dict(sample="a",ticket="t",receipts=[],status=action,current="Test")))
        self.parse=self.enterContext(mock.patch.object(language,"interpret",return_value=(response(),{})))
        self.send=self.enterContext(mock.patch.object(pt,"post",side_effect=self.post))

    def test_any_configured_profile_reads_feedback_with_the_same_checks(self):
        answer = response(approval="Approved",editor="passed",editor_quote="I made this up")
        for provider in ("claude", "codex"):
            profile = dict(name="reader",provider=provider,model="model-a",effort="low")
            self.m.p = dict(profiles=[dict(profile,name="other",model="model-b"),profile],feedback_worker="reader")
            self.assertEqual(monitor.worker_roles.feedback_reader(self.m.p),profile)
            raw = (json.dumps(dict(type="result",subtype="success",is_error=False,permission_denials=[],num_turns=1,
                                   session_id=str(uuid4()),modelUsage={"model-a":{"webSearchRequests":0}},
                                   result=json.dumps(answer))) if provider == "claude" else
                   "\n".join(map(json.dumps,[dict(type="thread.started",thread_id=str(uuid4())),
                       dict(type="turn.started"),dict(type="item.completed",item=dict(type="agent_message",
                       text=json.dumps(answer))),dict(type="turn.completed")])))
            with mock.patch("worker_cli.invoke",return_value=raw) as invoke:
                decision, meta = REAL_INTERPRET([dict(text="Approved")],None,profile,True,CHECKS)
            args = invoke.call_args.args[0]
            self.assertEqual(args[0],provider)
            self.assertIn("--disable" if provider == "codex" else "--tools",args)
            self.assertEqual(meta["provider"],provider)
            self.assertEqual(decision,dict(intent="approve",editor="pending",device="pending"))
        self.m.p = dict(self.m.p,feedback_worker="missing")
        with self.assertRaises(conn.ReadError):
            self.m.tick()

    def post(self,job,text):
        self.card["comments"].append(dict(author=dict(id="tester"),id="ack",text=text))

    def test_replay_and_fresh_verdict(self):
        self.m.tick()
        self.m.tick()
        self.assertEqual(self.send.call_count,1)
        self.parse.assert_called_once()
        self.m.complete_verdict.assert_not_called()
        self.items.append(dict(id="two",text="Editor passed and Android passed"))
        self.parse.return_value = (response(editor="passed",device="passed"),{})
        self.m.tick()
        self.m.complete_verdict.assert_called_once()
        self.assertEqual(self.m.record["decision"]["ids"],["one","two"])
        self.assertEqual(len(self.m.record["history"]),1)

    def test_incomplete_reply_clarifies_without_assuming_waivers(self):
        self.m.tick()
        self.items.append(dict(id="two",text="I approve without playing"))
        self.m.tick()
        question = self.send.call_args.args[1]
        self.assertIn("Please name each",question)
        self.assertIn("Unity Editor and Android",question)
        self.m.complete_verdict.assert_not_called()

    def test_lost_write_no_retry_and_readback(self):
        self.send.side_effect = conn.TemporaryReadError("timeout")
        for _ in range(2):
            with self.assertRaisesRegex(conn.ReadError,"Unconfirmed"):
                self.m.tick()
        self.send.assert_called_once()
        self.post(self.m,self.m.record["decision"]["text"])
        self.m.tick()
        self.assertEqual(self.m.record["decision"]["reply"],"ack")
        self.send.assert_called_once()

    def test_new_comment_during_inference_defers(self):
        def changed(*args):
            self.items.append(dict(id="two",text="Wait, please change it"))
            return response(editor="passed",device="passed"),{}
        self.parse.side_effect = changed
        self.m.tick()
        self.m.complete_verdict.assert_not_called()
        self.send.assert_not_called()

    def test_new_gate_or_edited_feedback_stops(self):
        self.m.tick()
        self.items[0]["text"]="Different"
        with self.assertRaises(conn.ReadError):
            self.m.tick()
        self.items[0]["text"]="Approved"
        self.items.append(dict(id="next",text="Editor passed"))
        self.m.gate_entry.return_value = dict(id="different")
        with self.assertRaises(conn.ReadError):
            self.m.tick()

    def test_revision_required_even_after_approval(self):
        self.parse.return_value = (response(intent="changes"),{})
        self.m.tick()
        self.assertEqual(self.m.record["rework"]["status"],"needs_worker_grant")
        self.items.append(dict(id="two",text="Approved"))
        self.parse.return_value = (response(editor="passed",device="passed"),{})
        self.m.tick()
        self.m.complete_verdict.assert_not_called()

    def prepare_acceptance(self):
        m = self.m
        del m.complete_verdict
        m.info.update(repo="org/project",base_branch="release",human="tester",destination="Ready to Merge",
                      list_id="f"*24)
        m.pr = SimpleNamespace(target="release")
        m.release = "b"*40
        m.receipt.update(number=11,url="https://example.invalid/pr")
        m.names = ["Test"]
        m.p.update(card="c"*24)
        m.stages = {"Test":"1"*24}
        m.board = TrelloBoard(dict(board_id="a"*24,workspace_id="b"*24),"mcp")
        self.enterContext(mock.patch.object(TrelloBoard,"member",return_value="tester"))
        m.s = dict(binding="job",halted=False,patch="patch",reviewed={"evidence":"pair"})
        m.j = mock.Mock(state=m.s)
        m.validate = mock.Mock()
        sample = dict(sample="one",ticket="card",receipts=["one","two","three"])
        m.show_gate = mock.Mock(return_value=(sample,dict(sample,feedback=dict(revision=1),status="approve",
                                                        current="Test",target="Ready to Merge")))
        self.items.append(dict(id="two",text="Editor passed, waive Android"))
        self.parse.return_value = (response(editor="passed",device="waived"),{})
        self.ready = self.enterContext(mock.patch("review_ready.ensure_ready"))
        return self.enterContext(mock.patch("board_job.BoardJob.move"))

    def test_real_acceptance_path_through_mock_move(self):
        move = self.prepare_acceptance()
        self.m.tick()
        self.ready.assert_called_once()
        move.assert_called_once_with(self.m,"Ready to Merge")
        self.assertEqual(self.m.s["verdict"]["head"],self.m.receipt["head"])
        self.assertEqual(self.m.s["verdict"]["device"],"waived")
        self.assertEqual(self.m.s["verdict"]["feedback"],self.m.record["decision"]["digest"])
        self.assertTrue(self.m.s["accepted"])
        self.assertEqual(self.m.show_gate.call_args.args[1],"accepted")

    def saved_approval(self, text):
        """An approval recorded by an earlier version, whose process ended before acceptance."""
        move = self.prepare_acceptance()
        self.items[-1]["text"] = text
        self.parse.return_value = (response(editor="passed",device="passed",editor_quote=text,device_quote=text),{})
        self.m.record["decision"] = dict(intent="approve",editor="passed",device="passed",action="approve",
                                         digest=dev.digest([self.m.key,self.items]),ids=[i["id"] for i in self.items],
                                         hashes=[dev.digest(i) for i in self.items])
        return move

    def test_saved_approval_is_read_again_with_current_rules(self):
        move = self.saved_approval("Editor passed. Android untested.")
        self.parse.return_value = (response(editor="passed",editor_quote="Editor passed"),{})
        self.m.show_gate.return_value[1].update(status="clarify")
        self.m.tick()
        move.assert_not_called()
        self.ready.assert_not_called()
        self.assertEqual(self.m.record["decision"]["action"],"clarify")
        self.assertIn("Android",self.m.record["decision"]["text"])
        self.m.tick()
        self.assertEqual(self.parse.call_count,1)
        move.assert_not_called()

    def test_clear_saved_approval_resumes_without_asking_again(self):
        move = self.saved_approval("Editor and Android both passed")
        self.m.tick()
        self.parse.assert_not_called()
        move.assert_called_once()

    def test_requested_move_is_never_reinterpreted_or_repeated(self):
        move = self.saved_approval("Editor passed. Android untested.")
        self.m.s["running"] = "accept"
        with self.assertRaises(conn.ReadError):
            self.m.tick()
        self.parse.assert_not_called()
        self.send.assert_not_called()
        move.assert_not_called()

    def test_last_moment_change_holds_the_transition(self):
        move = self.prepare_acceptance()
        self.m.pinned.side_effect = [None,conn.TemporaryReadError("new comment")]
        with self.assertRaises(conn.TemporaryReadError):
            self.m.tick()
        move.assert_not_called()
        self.assertNotIn("accepted",self.m.s)
        self.items.append(dict(id="three",text="Please change the color"))
        self.parse.return_value = (response(intent="changes"),{})
        self.m.pinned.side_effect = None
        self.m.show_gate.return_value[1]["status"] = "revise"
        self.m.tick()
        move.assert_not_called()
        self.assertIn("rework",self.m.record)
