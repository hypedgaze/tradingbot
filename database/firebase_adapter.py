"""Optional best-effort Firestore mirror. SQLite remains authoritative."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


class FirebaseMirror:
    def __init__(
        self,
        *,
        enabled: bool,
        project_id: str | None,
        credentials_json: str | None,
        credentials_path: str | None,
    ) -> None:
        self.enabled = enabled
        self.db = None
        if not enabled:
            return
        if not project_id:
            logger.warning("Firebase mirror disabled: FIREBASE_PROJECT_ID is missing.")
            return
        try:
            import firebase_admin
            from firebase_admin import credentials, firestore

            if not firebase_admin._apps:
                credential = None
                if credentials_json:
                    credential = credentials.Certificate(json.loads(credentials_json))
                elif credentials_path:
                    credential = credentials.Certificate(credentials_path)
                elif os.getenv("GOOGLE_APPLICATION_CREDENTIALS"):
                    credential = credentials.ApplicationDefault()
                if credential is not None:
                    firebase_admin.initialize_app(
                        credential,
                        options={"projectId": project_id},
                    )
                else:
                    firebase_admin.initialize_app(options={"projectId": project_id})
            self.db = firestore.client()
        except Exception as error:
            logger.warning("Firebase mirror unavailable (%s).", type(error).__name__)

    def write(self, collection: str, document_id: str, payload: dict[str, Any]) -> bool:
        if not self.enabled or self.db is None:
            return False
        try:
            self.db.collection(collection).document(document_id).set(payload, merge=True)
            return True
        except Exception as error:
            logger.warning("Firebase write failed (%s).", type(error).__name__)
            return False
