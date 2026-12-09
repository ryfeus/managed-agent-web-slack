"""Render the isolated Acme example with deployment-owned resource IDs."""

import hashlib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from managed_agents_app.policy.models import PolicyError


class AcmeDemo(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    team_id: str = Field(pattern=r"^T[A-Z0-9]{2,31}$")
    channel_id: str = Field(pattern=r"^[CG][A-Z0-9]{2,31}$")
    document_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,256}$")

    def policy(self) -> str:
        path = Path(__file__).with_name("acme-customer-doc.toml")
        if not path.is_file():
            path = Path(__file__).resolve().parents[4] / "examples/acme-customer-doc/appa.toml"
        try:
            template = path.read_text()
        except OSError as error:
            raise PolicyError("policy-unavailable") from error
        return template.replace("document_id:acme-rollout-doc)", f"document_id:{self.document_id})").replace(
            '"CACCTACME"', f'"{self.channel_id}"'
        )

    def binding(self) -> str:
        return hashlib.sha256(self.policy().encode()).hexdigest()
