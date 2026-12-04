from bot import Bot


class FakeGitHub:
    def __init__(self):
        self.runs = []

    def completed_runs(self, repo):
        return self.runs


class FakeTelegram:
    def __init__(self):
        self.sent = []
        self.fail = False

    def send(self, chat_id, text):
        if self.fail:
            raise RuntimeError("down")
        self.sent.append(text)


def run(id, attempt=1, conclusion="success"):
    return {"id": id, "run_attempt": attempt, "conclusion": conclusion, "name": "CI",
            "head_branch": "main", "html_url": f"https://example.com/{id}"}


def make(tmp_path):
    github, telegram = FakeGitHub(), FakeTelegram()
    return Bot(github, telegram, 42, ["me/app"], tmp_path / "state.json"), github, telegram


def test_first_check_is_silent_then_reports_new_once(tmp_path):
    bot, github, telegram = make(tmp_path)
    github.runs = [run(1)]
    bot.check_all()
    assert telegram.sent == []
    github.runs = [run(2, conclusion="failure"), run(1)]
    bot.check_all()
    bot.check_all()
    assert len(telegram.sent) == 1 and "❌" in telegram.sent[0]


def test_rerun_is_reported(tmp_path):
    bot, github, telegram = make(tmp_path)
    github.runs = [run(1)]
    bot.check_all()
    github.runs = [run(1, attempt=2)]
    bot.check_all()
    assert len(telegram.sent) == 1


def test_failed_send_is_retried_after_restart(tmp_path):
    bot, github, telegram = make(tmp_path)
    bot.check_all()
    github.runs = [run(5)]
    telegram.fail = True
    bot.check_all()
    restarted = Bot(github, FakeTelegram(), 42, ["me/app"], tmp_path / "state.json")
    restarted.check_all()
    assert len(restarted.telegram.sent) == 1


def test_ignores_foreign_chat(tmp_path):
    bot, _, telegram = make(tmp_path)
    bot.handle({"message": {"chat": {"id": 7}, "text": "/repos"}})
    assert telegram.sent == []
    bot.handle({"message": {"chat": {"id": 42}, "text": "/repos"}})
    assert telegram.sent == ["me/app"]
