# app.py
import os
import json
import hmac
import hashlib
import logging
from flask import Flask, request, abort, jsonify
from dotenv import load_dotenv

load_dotenv()
from db import init_db, is_event_processed, mark_event_processed
from syncer import Syncer

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("sync-app")

DB_PATH = os.getenv("DATABASE_PATH", "./sync.db")
init_db(DB_PATH)

env = {
    'GITHUB_TOKEN': os.getenv('GITHUB_TOKEN'),
    'GITHUB_REPO_OWNER': os.getenv('GITHUB_REPO_OWNER'),
    'GITHUB_REPO_NAME': os.getenv('GITHUB_REPO_NAME'),
    'TRELLO_KEY': os.getenv('TRELLO_KEY'),
    'TRELLO_TOKEN': os.getenv('TRELLO_TOKEN'),
    'TRELLO_LIST_ID_TODO': os.getenv('TRELLO_LIST_ID_TODO'),
    'TRELLO_LIST_ID_DONE': os.getenv('TRELLO_LIST_ID_DONE'),
}
syncer = Syncer(env, DB_PATH)

app = Flask(__name__)

def verify_github_signature(secret, payload, signature):
    if not signature:
        return False
    sha_name, signature = signature.split('=')
    if sha_name != 'sha256':
        return False
    mac = hmac.new(secret.encode(), msg=payload, digestmod=hashlib.sha256)
    return hmac.compare_digest(mac.hexdigest(), signature)

@app.route("/webhook/github", methods=["POST"])
def webhook_github():
    secret = os.getenv("GITHUB_WEBHOOK_SECRET")
    payload = request.get_data()
    signature = request.headers.get('X-Hub-Signature-256')
    if secret:
        if not verify_github_signature(secret, payload, signature):
            logger.warning("GitHub webhook signature verification failed")
            abort(401)
    event = request.headers.get('X-GitHub-Event', 'unknown')
    delivery = request.headers.get('X-GitHub-Delivery')  # unique event id
    if is_event_processed(DB_PATH, 'github', delivery):
        logger.info("Duplicate GitHub event %s, skipping", delivery)
        return jsonify({"status": "duplicate"}), 200

    data = request.json
    logger.info("Received GH event %s id=%s", event, delivery)
    try:
        if event == 'issues':
            action = data.get('action')
            if action == 'opened':
                syncer.gh_issue_created(DB_PATH, data)
            elif action in ('edited', 'reopened'):
                # Simple approach: update Trello card if mapping exists
                issue = data['issue']
                gh_id = issue['number']
                from db import get_mapping_by_github
                card_id = get_mapping_by_github(DB_PATH, gh_id)
                if card_id:
                    syncer.update_trello_card(card_id, name=issue['title'], desc=issue.get('body',''))
            elif action == 'closed':
                syncer.gh_issue_closed(DB_PATH, data)
        # mark processed
        mark_event_processed(DB_PATH, 'github', delivery)
    except Exception as e:
        logger.exception("Error processing GH webhook: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 500
    return jsonify({"status": "ok"}), 200

@app.route("/webhook/trello", methods=["HEAD", "POST"])
def webhook_trello():
    # Trello sends a HEAD to validate webhook endpoints (returns 200)
    if request.method == 'HEAD':
        return '', 200
    data = request.json
    # Trello action id is event id
    action_id = data['action']['id']
    if is_event_processed(DB_PATH, 'trello', action_id):
        logger.info("Duplicate Trello event %s, skipping", action_id)
        return jsonify({"status": "duplicate"}), 200
    try:
        action_type = data['action']['type']
        logger.info("Received Trello action %s id=%s", action_type, action_id)
        if action_type == 'createCard':
            syncer.trello_card_created(DB_PATH, data)
        elif action_type == 'updateCard' and 'listAfter' in data['action']['data']:
            syncer.trello_card_moved(DB_PATH, data)
        # other action types (updateCard for name/desc) could be handled similarly
        mark_event_processed(DB_PATH, 'trello', action_id)
    except Exception as e:
        logger.exception("Error processing Trello webhook: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 500
    return jsonify({"status": "ok"}), 200

if __name__ == "__main__":
    app.run(host=os.getenv('FLASK_HOST', '0.0.0.0'), port=int(os.getenv('FLASK_PORT', 5000)))
