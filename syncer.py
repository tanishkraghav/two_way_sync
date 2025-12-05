# syncer.py
import os
import time
import requests
import logging
from urllib.parse import urljoin

GITHUB_API = "https://api.github.com"
TRELLO_API = "https://api.trello.com/1"

logger = logging.getLogger(__name__)

class Syncer:
    def __init__(self, env, db_path):
        self.gh_token = env['GITHUB_TOKEN']
        self.gh_owner = env['GITHUB_REPO_OWNER']
        self.gh_repo = env['GITHUB_REPO_NAME']
        self.trello_key = env['TRELLO_KEY']
        self.trello_token = env['TRELLO_TOKEN']
        self.trello_list_todo = env['TRELLO_LIST_ID_TODO']
        self.trello_list_done = env['TRELLO_LIST_ID_DONE']
        self.db_path = db_path

    # ---------- Helpers ----------
    def _gh_headers(self):
        return {"Authorization": f"token {self.gh_token}", "Accept": "application/vnd.github+json"}

    def _trello_auth(self, params=None):
        base = {"key": self.trello_key, "token": self.trello_token}
        if params:
            base.update(params)
        return base

    def _request_with_retry(self, func, *args, **kwargs):
        max_retries = 4
        for attempt in range(1, max_retries + 1):
            try:
                return func(*args, **kwargs)
            except requests.RequestException as e:
                wait = 2 ** attempt
                logger.warning("Request failed attempt %s/%s: %s. Backing off %ss", attempt, max_retries, e, wait)
                time.sleep(wait)
        raise RuntimeError("Max retries exceeded")

    # ---------------- GitHub operations ----------------
    def create_github_issue(self, title, body):
        url = f"{GITHUB_API}/repos/{self.gh_owner}/{self.gh_repo}/issues"
        payload = {"title": title, "body": body}
        resp = self._request_with_retry(requests.post, url, json=payload, headers=self._gh_headers(), timeout=10)
        resp.raise_for_status()
        data = resp.json()
        logger.info("Created GitHub issue #%s", data['number'])
        return data

    def update_github_issue(self, issue_number, title=None, body=None, state=None):
        url = f"{GITHUB_API}/repos/{self.gh_owner}/{self.gh_repo}/issues/{issue_number}"
        payload = {}
        if title is not None:
            payload['title'] = title
        if body is not None:
            payload['body'] = body
        if state is not None:
            payload['state'] = state  # 'open' or 'closed'
        resp = self._request_with_retry(requests.patch, url, json=payload, headers=self._gh_headers(), timeout=10)
        resp.raise_for_status()
        return resp.json()

    # ---------------- Trello operations ----------------
    def create_trello_card(self, name, desc, list_id=None):
        if list_id is None:
            list_id = self.trello_list_todo
        url = f"{TRELLO_API}/cards"
        params = self._trello_auth({"idList": list_id, "name": name, "desc": desc})
        resp = self._request_with_retry(requests.post, url, params=params, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        logger.info("Created Trello card %s", data['id'])
        return data

    def update_trello_card(self, card_id, name=None, desc=None, idList=None):
        url = f"{TRELLO_API}/cards/{card_id}"
        params = self._trello_auth()
        if name is not None:
            params['name'] = name
        if desc is not None:
            params['desc'] = desc
        if idList is not None:
            params['idList'] = idList
        resp = self._request_with_retry(requests.put, url, params=params, timeout=10)
        resp.raise_for_status()
        return resp.json()

    def archive_trello_card(self, card_id):
        url = f"{TRELLO_API}/cards/{card_id}/closed"
        params = self._trello_auth({"value": "true"})
        resp = self._request_with_retry(requests.put, url, params=params, timeout=10)
        resp.raise_for_status()
        return resp.json()

    # ---------------- High-level sync operations ----------------
    def gh_issue_created(self, db, gh_event):
        # gh_event is the webhook payload for "issues" with action "opened"
        issue = gh_event['issue']
        gh_id = issue['number']
        title = issue['title']
        body = issue.get('body') or ''
        # check mapping
        from db import get_mapping_by_github, add_mapping
        existing = get_mapping_by_github(db, gh_id)
        if existing:
            logger.info("Mapping exists for GH issue %s -> Trello %s, skipping create", gh_id, existing)
            return existing
        card = self.create_trello_card(name=title, desc=f"{body}\n\n[GitHub issue: #{gh_id}]", list_id=self.trello_list_todo)
        add_mapping(db, gh_id, card['id'])
        logger.info("Linked GH issue #%s <-> Trello card %s", gh_id, card['id'])
        return card

    def gh_issue_closed(self, db, gh_event):
        issue = gh_event['issue']
        gh_id = issue['number']
        from db import get_mapping_by_github
        card_id = get_mapping_by_github(db, gh_id)
        if not card_id:
            logger.info("No trello mapping for GH issue %s", gh_id)
            return
        # archive or move to done
        self.update_trello_card(card_id, idList=self.trello_list_done)
        logger.info("Moved Trello card %s to DONE for closed GH issue %s", card_id, gh_id)

    def trello_card_created(self, db, trello_event):
        # Trello sends an 'action' object with type 'createCard'
        action = trello_event['action']
        data = action['data']
        card = data['card']
        card_id = card['id']
        name = card.get('name')
        desc = card.get('desc', '') or ''
        from db import get_mapping_by_trello, add_mapping
        existing = get_mapping_by_trello(db, card_id)
        if existing:
            logger.info("Mapping exists for Trello card %s -> GH #%s, skipping create", card_id, existing)
            return existing
        issue = self.create_github_issue(title=name, body=f"{desc}\n\n[Trello card: {card_id}]")
        add_mapping(db, issue['number'], card_id)
        logger.info("Linked Trello card %s <-> GH issue #%s", card_id, issue['number'])
        return issue

    def trello_card_moved(self, db, trello_event):
        # When card moved to DONE list -> close GH issue
        action = trello_event['action']
        data = action['data']
        card = data['card']
        card_id = card['id']
        list_after = data.get('listAfter', {})
        if list_after.get('id') != self.trello_list_done:
            logger.info("Card moved to non-DONE list %s, ignoring", list_after.get('id'))
            return
        from db import get_mapping_by_trello
        gh_issue_num = get_mapping_by_trello(db, card_id)
        if not gh_issue_num:
            logger.info("No mapping for trello card %s", card_id)
            return
        self.update_github_issue(gh_issue_num, state='closed')
        logger.info("Closed GH issue #%s due to Trello card %s moved to DONE", gh_issue_num, card_id)
