import json
import logging
import os
import time
from pathlib import Path

import requests

log = logging.getLogger("deploybot")


class GitHub:
    def __init__(self, token=None, session=None):
        self.session = session or requests.Session()
        self.headers = {"Accept": "application/vnd.github+json"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def completed_runs(self, repo):
        response = self.session.get(
            f"https://api.github.com/repos/{repo}/actions/runs",
            headers=self.headers,
            params={"status": "completed", "per_page": 20},
            timeout=15,
        )
        response.raise_for_status()
        return response.json()["workflow_runs"]

    def jobs(self, repo, run_id, attempt):
        response = self.session.get(
            f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs",
            headers=self.headers,
            params={"per_page": 100},
            timeout=15,
        )
        response.raise_for_status()
        return response.json()["jobs"]


class Telegram:
    def __init__(self, token, session=None):
        self.base = f"https://api.telegram.org/bot{token}"
        self.session = session or requests.Session()

    def call(self, method, timeout=15, **data):
        response = self.session.post(f"{self.base}/{method}", json=data, timeout=timeout)
        if not response.ok:
            raise RuntimeError(f"Telegram {method}: HTTP {response.status_code}")
        return response.json()["result"]

    def send(self, chat_id, text):
        self.call(
            "sendMessage",
            chat_id=chat_id,
            text=text[:4096],
            link_preview_options={"is_disabled": True},
        )

    def updates(self, offset, wait):
        response = self.session.post(
            f"{self.base}/getUpdates",
            json={"offset": offset, "timeout": wait},
            timeout=wait + 10,
        )
        if not response.ok:
            raise RuntimeError(f"Telegram getUpdates: HTTP {response.status_code}")
        return response.json()["result"]


def run_key(run):
    return f"{run['id']}:{run.get('run_attempt', 1)}"


def failed_steps(jobs):
    lines = []
    for job in jobs:
        if job["conclusion"] != "failure":
            continue
        lines.append(f"Впала задача: {job['name']}")
        lines.extend(
            f"Крок: {step['name']}"
            for step in job.get("steps", [])
            if step["conclusion"] == "failure"
        )
    return lines


def format_run(repo, run, details=()):
    icon = {"success": "✅", "failure": "❌", "cancelled": "⚪"}.get(run["conclusion"], "⚠️")
    return "\n".join(
        [
            f"{icon} {repo}: {run['name']}",
            f"Гілка: {run['head_branch']}",
            f"Результат: {run['conclusion']}",
            *details,
            run["html_url"],
        ]
    )


def describe_error(error):
    if isinstance(error, requests.RequestException):
        status = getattr(error.response, "status_code", "")
        return f"{type(error).__name__} {status}".strip()
    return str(error)


class Bot:
    def __init__(self, github, telegram, chat_id, repos, state_path):
        self.github = github
        self.telegram = telegram
        self.chat_id = str(chat_id)
        self.repos = repos
        self.state_path = Path(state_path)
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.state_path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.state))
        temp.replace(self.state_path)

    def describe(self, repo, run):
        details = []
        if run["conclusion"] == "failure":
            try:
                details = failed_steps(self.github.jobs(repo, run["id"], run.get("run_attempt", 1)))
            except requests.RequestException as error:
                log.warning("%s: %s", repo, describe_error(error))
        return format_run(repo, run, details)

    def check_repo(self, repo):
        runs = self.github.completed_runs(repo)
        if repo not in self.state:
            self.state[repo] = [run_key(r) for r in runs]
            self.save()
            return 0
        sent = 0
        for run in reversed(runs):
            key = run_key(run)
            if key in self.state[repo]:
                continue
            self.telegram.send(self.chat_id, self.describe(repo, run))
            self.state[repo] = (self.state[repo] + [key])[-200:]
            self.save()
            sent += 1
        return sent

    def check_all(self):
        for repo in self.repos:
            try:
                self.check_repo(repo)
            except Exception as error:
                log.warning("%s: %s", repo, describe_error(error))

    def reply_to(self, text):
        command = text.split()[0].split("@")[0] if text.strip() else ""
        if command in ("/start", "/help"):
            return "Команди:\n/repos - список репозиторіїв\n/status - останні запуски"
        if command == "/repos":
            return "\n".join(self.repos)
        if command == "/status":
            lines = []
            for repo in self.repos:
                try:
                    runs = self.github.completed_runs(repo)
                    lines.append(self.describe(repo, runs[0]) if runs else f"{repo}: запусків немає")
                except requests.RequestException:
                    lines.append(f"{repo}: GitHub недоступний")
            return "\n\n".join(lines)
        return None

    def handle(self, update):
        message = update.get("message") or {}
        if str(message.get("chat", {}).get("id")) != self.chat_id:
            return
        reply = self.reply_to(message.get("text", ""))
        if reply:
            self.telegram.send(self.chat_id, reply)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    repos = [r.strip() for r in os.environ["REPOS"].split(",") if r.strip()]
    interval = int(os.environ.get("CHECK_INTERVAL", "120"))
    bot = Bot(
        GitHub(os.environ.get("GITHUB_TOKEN")),
        Telegram(os.environ["TELEGRAM_TOKEN"]),
        os.environ["TELEGRAM_CHAT_ID"],
        repos,
        os.environ.get("STATE_FILE", "data/state.json"),
    )
    offset, next_check = 0, 0.0
    log.info("Бот запущений, репозиторіїв: %d", len(repos))
    while True:
        if time.monotonic() >= next_check:
            bot.check_all()
            next_check = time.monotonic() + interval
        try:
            for update in bot.telegram.updates(offset, 20):
                offset = update["update_id"] + 1
                bot.handle(update)
        except requests.RequestException as error:
            log.warning("Telegram: %s", type(error).__name__)
            time.sleep(5)
        except RuntimeError as error:
            log.warning("%s", error)
            time.sleep(5)


if __name__ == "__main__":
    main()