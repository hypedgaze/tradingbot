"""Optional best-effort Firestore mirror. SQLite remains authoritative."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def resolve_credentials_path(configured: str | None) -> str | None:
    """Resolve a service-account path, tolerating stray whitespace.

    A relative path is resolved against the project root rather than the current
    working directory, so the service finds the file regardless of where it was
    started from.
    """
    if not configured:
        return None
    candidate = configured.strip().strip('"').strip("'")
    if not candidate:
        return None
    direct = Path(candidate).expanduser()
    if direct.is_file():
        return str(direct)
    relative = (PROJECT_ROOT / candidate).resolve()
    if relative.is_file():
        return str(relative)
    fallback = PROJECT_ROOT / Path(candidate).name
    if fallback.is_file():
        logger.warning(
            "Firebase credentials were not at the configured path; using %s instead.",
            fallback.name,
        )
        return str(fallback)
    logger.warning("Firebase credentials file was not found at the configured path.")
    return None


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
        self.unavailable_reason: str | None = None
        if not enabled:
            self.unavailable_reason = "FIREBASE_ENABLED is false"
            return
        if not project_id:
            self.unavailable_reason = "FIREBASE_PROJECT_ID is missing"
            logger.warning("Firebase mirror disabled: FIREBASE_PROJECT_ID is missing.")
            return
        credentials_path = resolve_credentials_path(credentials_path)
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
            self._verify_connectivity()
        except Exception as error:
            self.unavailable_reason = type(error).__name__
            self.db = None
            logger.warning("Firebase mirror unavailable (%s).", type(error).__name__)

    def _verify_connectivity(self) -> None:
        """Confirm Firestore actually answers before reporting the mirror live.

        Importing the SDK and building a client succeeds even when the Firestore
        API is disabled for the project, so connectivity is proven with a real
        read rather than assumed from configuration.
        """
        if self.db is None:
            return
        next(self.db.collection("_fno_connectivity").limit(1).stream(), None)

    @property
    def available(self) -> bool:
        return self.enabled and self.db is not None

    def write(self, collection: str, document_id: str, payload: dict[str, Any]) -> bool:
        if not self.enabled or self.db is None:
            return False
        try:
            self.db.collection(collection).document(document_id).set(payload, merge=True)
            return True
        except Exception as error:
            logger.warning("Firebase write failed (%s).", type(error).__name__)
            return False
