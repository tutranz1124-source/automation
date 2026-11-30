"""Bounded local configuration loading and canonical profile fingerprints."""
import hashlib
import json
from pathlib import Path
import yaml
from .contracts import ProjectProfile

MAX_PROFILE_BYTES = 128 * 1024


class ProfileLoader(yaml.SafeLoader):
    """Reject ambiguous duplicate mapping keys and YAML aliases."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise yaml.YAMLError("Mapping keys must be unique strings")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def load_profile(path: Path) -> ProjectProfile:
    with path.open("rb") as stream:
        raw = stream.read(MAX_PROFILE_BYTES + 1)
    if len(raw) > MAX_PROFILE_BYTES:
        raise ValueError("Profile exceeds size limit")
    return ProjectProfile.model_validate(yaml.load(raw.decode("utf-8"), Loader=ProfileLoader))


def profile_json(profile: ProjectProfile) -> str:
    return json.dumps(profile.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def profile_digest(profile: ProjectProfile) -> str:
    return hashlib.sha256(profile_json(profile).encode("utf-8")).hexdigest()
