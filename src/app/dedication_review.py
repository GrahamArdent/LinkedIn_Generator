"""Optional adapter on the existing loopback server; owners retain their stores.

The trusted backend origin and intended account are operator configuration, never
link inputs. A phone open always authenticates, checks live selection, then reads
the original Dedication receipt before considering first admission.
"""
from datetime import datetime, timezone
import json
import re
import uuid
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ReviewAdapter:
    def __init__(self, app, origin, account, key, *, allow_loopback=False):
        url = urlsplit(origin)
        if (url.path not in ('', '/') or url.query or url.fragment or url.username
                or not url.hostname or not (url.scheme == 'https' or
                allow_loopback and url.scheme == 'http' and url.hostname == '127.0.0.1')):
            raise ValueError('INVALID_REVIEW_BACKEND')
        self.app, self.origin, self.account, self.key = app, origin.rstrip('/'), str(uuid.UUID(account)), key

    def remote(self, path, token, payload=None):
        request = Request(self.origin + path,
                          data=None if payload is None else json.dumps(payload).encode(),
                          headers={'Authorization': 'Bearer ' + token, 'apikey': self.key,
                                   'Content-Type': 'application/json'})
        try:
            with build_opener(NoRedirect).open(request, timeout=20) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            # Only an authoritative 404 permits a first admission. No retry on
            # transport failure, timeout, invalid auth or an uncertain POST.
            if exc.code == 404:
                return 404, None
            raise ValueError('REVIEW_BACKEND_REFUSED') from None
        except (OSError, ValueError):
            raise ValueError('REVIEW_RESULT_UNCERTAIN_REOPEN_ORIGINAL') from None

    def link(self, item, *, expected_brief, expected_text):
        preview=self.app.review_preview(item,expected_brief=expected_brief,expected_text=expected_text)
        return {'review_link':'dedication://linkedin-preview/'+self.account+'/'+preview['preview_sha256'],
                'account_id':self.account,'preview_sha256':preview['preview_sha256']}

    def authenticate(self, token, account):
        if account != self.account or not token:
            raise ValueError('REVIEW_ACCOUNT_MISMATCH')
        status, user = self.remote('/auth/v1/user', token)
        if status != 200 or user.get('id') != self.account:
            raise ValueError('REVIEW_ACCOUNT_MISMATCH')

    def selected(self, digest):
        if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
            raise ValueError('INVALID_REVIEW_DIGEST')
        # Only live owner selections count; immutable historical receipts don't.
        for item in self.app.store.writing_list():
            current = item['current_text']
            if current and current['brief_revision'] == item['brief_revision']:
                preview = self.app.review_preview(item['id'], expected_brief=item['brief_revision'],
                                                  expected_text=current['version'])
                if preview['preview_sha256'] == digest:
                    return preview
        raise ValueError('STALE_REVIEW_SELECTION')

    @staticmethod
    def receipt_id(digest):
        import hashlib
        return str(uuid.UUID(bytes=hashlib.md5(('linkedin-preview/v1:' + digest).encode()).digest(), version=3))

    def open(self, token, account, digest):
        self.authenticate(token, account)
        preview = self.selected(digest)
        receipt_id = self.receipt_id(digest)
        route = '/functions/v1/dedication-api/v1'
        status, envelope = self.remote(route + '/linkedin-previews/' + receipt_id, token)
        if status == 404:
            # Check again immediately before the only possible mutation.
            if self.selected(digest) != preview:
                raise ValueError('STALE_REVIEW_SELECTION')
            status, envelope = self.remote(route + '/commands/linkedin-preview', token, {
                'command_id': receipt_id, 'command_type': 'intake_linkedin_preview',
                'issued_at': datetime.now(timezone.utc).isoformat(), 'payload': {'preview': preview}})
        result = envelope.get('result', {}) if envelope else {}
        if status != 200 or result.get('receipt_id') != receipt_id or result.get('preview') != preview:
            raise ValueError('REVIEW_RECEIPT_MISMATCH')
        if self.selected(digest) != preview:
            raise ValueError('STALE_REVIEW_SELECTION')
        return {**result, 'account_id': account,
                'feedback': [e['payload'] for e in self.app.show(preview['item_id'])['events']
                             if e['kind'] == 'feedback' and e['payload'].get('review_package_sha256') == digest]}

    def feedback(self, token, account, digest, data):
        # Does not create a receipt: capture is tied to an already opened review.
        self.authenticate(token, account)
        preview = self.selected(digest)
        receipt_id = self.receipt_id(digest)
        status, envelope = self.remote('/functions/v1/dedication-api/v1/linkedin-previews/' + receipt_id, token)
        if status != 200 or envelope['result'].get('preview') != preview:
            raise ValueError('REVIEW_RECEIPT_MISMATCH')
        if set(data) - {'decision', 'note', 'submission_id', 'test_only'}:
            raise ValueError('INVALID_REVIEW_FEEDBACK')
        submission = str(uuid.UUID(data['submission_id']))
        return self.app.feedback(preview['item_id'], {
            **data, 'submission_id': submission, 'reviewer_account': account,
            'review_receipt_id': receipt_id, 'review_package_sha256': digest,
            'candidate_hash': preview['text_sha256'], 'brief_revision': preview['brief_revision'],
            'text_version': preview['text_version']})
