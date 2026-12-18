"""The Codex adapter's mechanical role registry.

This module is deliberately limited to mechanical role facts.  Controller
routing remains model-authored, and Core has no dependency on this registry.
The registry includes the persistent Controller entry for CLI compatibility;
only entries with a native profile participate in the named-role lifecycle.
"""
from __future__ import annotations
from dataclasses import dataclass, replace
from pathlib import Path
import re


@dataclass(frozen=True)
class RoleSpec:
    """Semantic identity and instructions for one adapter role.

    The Core package deliberately does not consume this object.  It belongs
    to the Codex adapter and is kept separate from native execution facts so
    that a role's meaning is not coupled to one host binding.
    """

    id: str
    instructions: str
    purpose: str = ""


@dataclass(frozen=True)
class CodexExecutionBinding:
    """Mechanical Codex execution facts for one role."""

    model: str | None = None
    reasoning_effort: str | None = None
    native_profile: str | None = None
    astra_medium_native_profile: str | None = None
    exceptional_native_profile: str | None = None
    native_aliases: tuple[str, ...] = ()
    generated_profile: bool = False
    profile_filename: str | None = None
    repo_write_allowed: bool = False
    allowed_delegation_targets: frozenset[str] = frozenset()
    controller_control_state_modification_allowed: bool = False
    legacy_profile_hashes: frozenset[str] = frozenset()
    telemetry_notice: bool = False
    write_denial_code: str | None = None
    write_denial_reason: str | None = None
    orchestration_metric: str | None = None
    role_id: str = ""

    @property
    def default_model(self) -> str | None:
        """Compatibility spelling used by the phase-one adapter API."""
        return self.model


@dataclass(frozen=True)
class RoleRegistration:
    """The single ordered registry entry: one semantic spec and one binding."""

    spec: RoleSpec
    binding: CodexExecutionBinding

    @property
    def id(self) -> str:
        return self.spec.id


# A descriptive alias makes the pair easy to discover for external adapter
# consumers without creating a second registry.
RoleBinding = RoleRegistration


@dataclass(frozen=True)
class RoleDefinition:
    """Phase-one compatibility view of a role registration.

    New code should use :func:`get_role` and :func:`get_codex_binding`.  This
    flattened constructor remains available for existing tests and external
    adapter consumers while the canonical registry stores ``RoleSpec`` plus
    ``CodexExecutionBinding``.
    """

    id: str
    default_model: str | None
    reasoning_effort: str | None
    native_profile: str | None
    instructions: str
    repo_write_allowed: bool
    allowed_delegation_targets: frozenset[str]
    controller_control_state_modification_allowed: bool
    generated_profile: bool
    profile_filename: str | None
    legacy_profile_hashes: frozenset[str] = frozenset()
    native_aliases: tuple[str, ...] = ()
    telemetry_notice: bool = False
    write_denial_code: str | None = None
    write_denial_reason: str | None = None
    orchestration_metric: str | None = None
    exceptional_native_profile: str | None = None
    astra_medium_native_profile: str | None = None

    @property
    def spec(self) -> RoleSpec:
        return RoleSpec(self.id, self.instructions)

    @property
    def binding(self) -> CodexExecutionBinding:
        return CodexExecutionBinding(
            model=self.default_model,
            reasoning_effort=self.reasoning_effort,
            native_profile=self.native_profile,
            astra_medium_native_profile=self.astra_medium_native_profile,
            exceptional_native_profile=self.exceptional_native_profile,
            native_aliases=self.native_aliases,
            generated_profile=self.generated_profile,
            profile_filename=self.profile_filename,
            repo_write_allowed=self.repo_write_allowed,
            allowed_delegation_targets=self.allowed_delegation_targets,
            controller_control_state_modification_allowed=self.controller_control_state_modification_allowed,
            legacy_profile_hashes=self.legacy_profile_hashes,
            telemetry_notice=self.telemetry_notice,
            write_denial_code=self.write_denial_code,
            write_denial_reason=self.write_denial_reason,
            orchestration_metric=self.orchestration_metric,
        )


_WAITING_INSTRUCTIONS = (
    "After independent work, one long wait_agent for a necessary unfinished direct Scanner. "
    "Use FINAL once. Check status once on wake-only, reassess timeouts. UNKNOWN without proof."
)

_SCANNER_BOUNDARY = (
    'One pending/active Scanner for new facts only. Use thaliris-investigator, fork_turns="none" (V2) '
    'or fork_context=false (V1). Never select Astra. Reuse only after proved completion.'
)

_SHARED_BOUNDARIES = (
    "Honor handoff and invariants. Controller owns routing and acceptance.",
)

_SHARED_OUTPUT = (
    "Literal pinned runner (including --help), separate tool call, no shell variables. "
    "Use assigned managed root, never infer from cwd. Record decisive facts via "
    "--root <assigned project> task-observe --text 'fact' --source-path 'file:line' (or --source-command 'command'). "
    "If unbound, cite sources in FINAL.",
    "Run task-verify --role <your role> --check <id> only for IDs declared in handoff. "
    "If none, verify with evidence. Owned long commands use execution-wait --tool-source.",
    "Keep raw material local. Report decisive facts, conflicts and gaps once. "
    "End FINAL with one index block, at most 5 claims, adverse first, ≤300 chars each. "
    "Use exact handoff requirement_refs, supports/contradicts/unknown and check/read/inference. "
    "No refs or claims means body none.\n"
    "\x60\x60\x60thaliris-claims\n"
    '{"claims":[{"requirement":"<one value from requirement_refs>","polarity":"supports","text":"Observed result",'
    '"evidence":"<check id or path:line>","basis":"check"}]}\n'
    "\x60\x60\x60",
)

# Shown to the parent in the native tool list before the child receives its mission.
_ROLE_PURPOSES = {
    "investigator": "Find missing facts and cite sources, or screen a batch by supplied rules. Read only.",
    "curator": "Reconcile selected durable knowledge and INDEX entries from supplied evidence.",
    "reasoning-specialist": "Synthesize known facts into testable plans or challenge a proposed direction. Read only.",
    "implementer": "Deliver a settled design or routine UI workflow. Return unresolved creative choices.",
    "focused-implementer": "Implement and iterate on layout, animation or coupled behavior.",
    "reviewer": "Independently challenge a finished candidate against its criteria. Read only.",
    "verifier": "Run specified readiness, synchronization and compatibility checks. Read only.",
}

_EXECUTOR_MISSION = (
    "Use real inputs. Render from canonical sources, fix local defects and verify the result end to end.",
)

_ROLE_MISSIONS = {
    "investigator": (
        "Read only. Cite facts and gaps. Screen by supplied rules only. Flag uncertainty and leave taste judgments open.",
    ),
    "curator": (
        "Reconcile only selected records and INDEX from supplied evidence. Preserve provenance "
        "and applicability. Report gaps or no change.",
        "Use document-maintain with exact digests and task revision CAS for existing files. "
        "Use task-promote only for new .agent-memory/ non-INDEX Markdown with id, path and text.",
    ),
    "reasoning-specialist": (
        "Read only. Plan from supplied facts or independently challenge the proposed direction. "
        "Separate inference from evidence and identify tests that distinguish hypotheses.",
    ),
    "implementer": (
        "Deliver settled work. For UI tasks, complete the authorized workflow and cite the observed final state. "
        "If creative direction or design remains open, return the gap and evidence to Controller without changing roles.",
        *_EXECUTOR_MISSION,
    ),
    "focused-implementer": (
        "Resolve coupled changes or implement non-code artifacts. Delegate only separable bulk discovery.",
        "Choose checks for observable results and compatibility. For visual work inspect rendered layouts and animation frames over time "
        "as applicable, including transitions in motion. UI examples include main interaction, narrow layout and error recovery.",
        *_EXECUTOR_MISSION,
    ),
    "reviewer": (
        "Read only. Independently challenge acceptance and cross-boundary invariants. Cite defects, conflicts and gaps "
        "by criterion. READY requires positive evidence of critical closure.",
    ),
    "verifier": (
        "Read only. Check selected readiness, change boundaries, source/derived synchronization and compatibility. "
        "Report evidence and gaps by criterion.",
    ),
}

_SCANNER_PARENTS = frozenset({"implementer", "focused-implementer", "reviewer"})

# Native taste work pins a release independently of ordinary routing defaults.
TASTE_MODEL = "gpt-6.3-astra"
HIGH_OR_ABOVE = ("high", "xhigh", "max", "ultra", "persistent")
_RETURN_TASTE = "Return creative or aesthetic decisions to Controller."
_TASTE_PURPOSES = {
    "focused-implementer": "With work=creative, create and refine the piece.",
    "reviewer": "With work=ideate, propose concepts. With work=critique, assess the experience.",
}
_TASTE_MISSIONS = {
    "focused-implementer": (
        f"Only when the parent handoff selects work=creative ({TASTE_MODEL} high+), make original choices "
        "for the audience. Try the whole piece in its medium at its intended pace before polishing details. "
        "Revise what most weakens its effect and check again. Surface a failing premise early.",
    ),
    "reviewer": (
        f"Only when the parent handoff selects work=ideate ({TASTE_MODEL} high+), propose distinct directions. "
        "Vary structure or viewpoint. Give each a defining moment, risk and cheap test. "
        "Read only. Leave selection and production open.",
        f"Only when the parent handoff selects work=critique ({TASTE_MODEL} high+), judge aesthetic quality. "
        "Read only. Experience the whole candidate at its intended pace or report what you missed. "
        "Judge audience impact and coherence separately. Cite the decisive moment and one change worth testing. "
        "Separate taste from technical defects.",
    ),
}


def _instructions(role: str, *, technical_only: bool = False) -> str:
    mission = _ROLE_MISSIONS[role]
    output = _SHARED_OUTPUT
    if technical_only:
        mission += ("Technical work and evidence only. " + _RETURN_TASTE,)
    elif role in _TASTE_MISSIONS:
        mission = (
            *_TASTE_MISSIONS[role],
            "Otherwise stay technical and return creative or aesthetic decisions to Controller.",
            "For technical assignments only. " + " ".join(mission),
        )
        output = ("For creative assignments lead with the proposal, piece or critique. "
                  "Cite only decisive evidence and gaps. Distinguish predictions from observations.", *output)
    elif role not in {"investigator", "implementer"}:
        mission += (_RETURN_TASTE,)
    boundaries = _SHARED_BOUNDARIES
    if role in _SCANNER_PARENTS:
        boundaries += (_SCANNER_BOUNDARY, _WAITING_INSTRUCTIONS)
    else:
        boundaries += ("Do not delegate.",)
    return "\n\n".join(
        heading + "\n\n" + "\n".join("- " + item for item in items)
        for heading, items in (
            ("### Role Mission", mission),
            ("### Hard Boundaries", boundaries),
            ("### Output Contract", output),
        )
    )


def profile_spec(role: str, profile_name: str, model: str | None = None, effort: str | None = None) -> RoleSpec:
    """Keep both selector and mission technical when the fixed binding rules out taste."""
    spec = get_role(role)
    if spec is None:
        raise ValueError(f"unknown role: {role}")
    if role in _TASTE_MISSIONS:
        binding = get_codex_binding(role)
        if profile_name not in {binding.native_profile, binding.astra_medium_native_profile, binding.exceptional_native_profile}:
            raise ValueError(f"unknown {role} profile: {profile_name}")
        fixed = model is not None or effort is not None
        if profile_name == binding.astra_medium_native_profile or (
            fixed and (model != TASTE_MODEL or effort not in HIGH_OR_ABOVE)
        ):
            return replace(spec, instructions=_instructions(role, technical_only=True))
        return replace(spec, purpose=f"{_TASTE_PURPOSES[role]} {spec.purpose}")
    return spec


def profile_instructions(role: str, profile_name: str, model: str | None = None, effort: str | None = None) -> str:
    return profile_spec(role, profile_name, model, effort).instructions


def demand_role_procedures() -> str:
    """Return the detailed role procedures for the generated project reference."""
    return Path(__file__).with_name("role_procedures.md").read_text(encoding="utf-8").strip()


# Exact SHA-256 identities of bytes emitted by earlier Thaliris adapters.
# These are role-owned installation metadata, not a current-HEAD ownership
# claim.  Keeping them with the profile definitions preserves safe migration.
# The 9b5bcf2 Curator profile is pinned below because its exact bytes become
# legacy when the Curator instructions change; the historical renderer is
# independently exercised in tests/test_roles.py.
_LEGACY_PROFILE_HASHES = {
    # Exact Investigator profile emitted by ec1ad7b immediately before the
    # result-contract update; tests re-render it from that immutable revision.
    "investigator": frozenset("0720619c1d0b85b80a2981597fcd60086a1bddc7f03f48f88cc8f75c1128d872 199d7b9cb1fb8d1a3536df07395a420b9476ee66d13a4a9ca6d6442215d9e7b8 44781edb6a654db482adafdc20b16f75cdebded2e62e8d86376aefc577a3ae55 f5623ba40d585b1760511344488d71c53e8c08a8c0ad8cbd1b76b268ae02c70f 55ef42ac18d46ed5fe2c624ed0be2c16956ab4fe91dd1e64b6ef3a07bae01cb1 307a3e90b32cf7dcde3cac3c683b3e16f5e13c147191e82e45109a75a6984ff4 188e8cc62bfd8e1f37f3068193deb37431c5ea49356adc99b8873a47e817fbdd caa08fc96fdcff0a47fa05cb8ebba32d93a3336fec64b0a9c93d5467cc3009be c917f0b601dcd689afbb443b98c6b12733d5738ed908a112a5c7948f3321edf9 4fe5345865638896c3cc042a66e1853d5d969763d64b6e9076b6d3bc25fe3091 ee818487dd21dacd9040e710d0fa3b4ca32524407d70981e03d11a600dcb81a6".split()),
    "curator": frozenset("8026959290edeb86d66ee86f9b5db286e7fb31c28c95ec2c42ec8be7f2cda515 f6827c30074554b809b50414bde31146354ec6898fe8bd13a43402134c8b6476 a98489c08e6af01165629b6848667700956d749bf8a676a30ac479c729d916fa 64fece15a4e47b77641039abbf9f7c9a1daab4581b9faa0c066fd7d0c7cab4d4 d11534e931c1c17b51bd846a487ac6609b56db018f5abb6b5ed6991b5b6a71b3 b902b77ca7f0f77f6305cb8bec3e7bf1c8386805a312b816e2a99e1794e9a1f7 0467fdaba8aeefb76b52d10995778e4e01a2f98c7dec05da58134abad0feccff 7779da9180597f1235f2c3893088743b0baafa55b4edad1e9319774f88ae8e6a".split()),
    "reasoning-specialist": frozenset("7e596a38e95606b684b17f25cc0eecb3163aef7d65d36110f6496b3ab7d53692 960190bb4b67b02e7616bcf6dbd71192bcc79327fb0ed72e6f23b3815819afd0 d2191d59621e2765ae7642ca1648d96b4dbfb1a82293a8a02bf8642328fb58a7 60a87a06e97602f10f7f3842061c6eba551e78f76a8fa99b17ba377f48d22117 13b3283ad629bb6d32fe3613462694be14fba3a24c547aa791e1e651c0b3106d 17616dddc351c20f5c98a30a0506253322d0cc5f6480d89690c7a08a70592557 5a22321413193d571a4a3b9189d45951ffda93cefde26f2f3999982233d17a01 813b16ca10985e8e602ee3295eb093115de4505db9cdc9cc6cbd9ef9ad192efd 708bee8d038cdd44bc8b75ee399ff8de09fa9a65e9d46f7060d75a82f04c19aa 1fa5af05b543d22efc20cc8eb7813da51e63a63c58b02bea6c2109918aa5d9d9 b7a6c8ae5655205dbb16a7d90af09a06a21daad78170cc8e55509304770d5b10".split()),
    "focused-implementer": frozenset("b4ff152b4a3978f31c7b80891a839bf1bd8408336fe19b2c8c27d42bf88d0311 9b412596980063afae0a4678043e09ca6f3509735e55f373119c3da3655831ef 501fc4fc95c883f9249c649e6477a7d98babd97e41942b036da94e0086c3f662".split()),
    "implementer": frozenset("a91e41c67930071db4d6eb45342526cbbf67af6d4fda13d1c847d18f28816a35 a1c7a46981512c7e8067dd5e40e193a0b54e34384aefc2b28950d5c6ccb5af9a d24ee0de8a22409bd5a3c9f1359079c4d6c7ccfbb14f65842e84f21ab0a5aa96 360d49c46afe280f85d6857575a12a9eeeff93d1f9aedb4b00ef2a2aa7c8b078 4028038b2153e56881140dabdc9165d2d1866fa737635e33599dc4d3cef0342f a463ea49f2cc308b6457ab63612a5f6b257f7462470118537961315b8e757ed1 fd0e28d2f1cce4f639a34b123bd647c9cd64d8b90fd5fb54a1e8353ecde924ad 7f85c22eb8ca508622b39bb8708e6bd617de3139f9de012ee29d166d4a3aad1e 3fcfcf2a04a8ef9e3a5c52f7414664b3a0d0fbc7f036c2558da1cb8baf955d95 0780f180cd71a9b6a73fef0eb61ca42f32fd048ccd12b0564f2afd68e7ed6143 55c1ea16853dcc4f5a4617005e57a939cd4dcd773e2fd24c5e0911ea3c9e90c0".split()),
    "verifier": frozenset("df6b0e82979329f15318356d060c2321095a2de7941539dfa0e007f08f2c2ff4 fa1585e8df2c9136eed055f22e85594805c62a0cec0d6387700dd4959fe9dc19".split()),
    "reviewer": frozenset("ae56701985a1d27a2daea326819fa0e93b4350eb6e65d1a299daf198126a7a9a c43274a3f9cb3f93cd662b6477f1dfd07c170c24324c1364df5f59205851b17b d0f488e226888c6a8f6e39ab1deeb1125d3c0e9474dba47af47ec3eab2da45c2 ae51394874f0b35dc2b39577d471bf2f07533962363cdb7ad56e6e08a3860887 322534fb6f2b2abc312bd04a76e477e3e128cf6a194da5817ecaabd0678aa397 b038486edb2c381631e458adac2bff12fbcdc09233b5b1b8f59aeee9dc0e9774 720ef66c9f6023d961ddc1a3329ec4ae3fdf7fe2f6b1252034a7117f5990a125 4cec33fef9151d2ba60483a72b49ccd7dadd0b5c044a69f00f468e71c489fe07 8999980daf617644a36da7579626f122b6c279ad54e055bbaf8242daedbd36c2 b9b3b50f89b1dd7c5f5eaf2ee558b6881b014d66f6b30bc20244f361ebc721d7 e281f8c25451cbccb1509fa07814e4cfeaa8ae113402fc2db9a6c63a165bc1e6 96257cc1ed5c88b37de73e2c355c17c6b1ab26620210effe5b3283c776d0e4b9 357e9364404a2ab249c27ad3a2c93305f38db5afbbec1b56b58ee5e0817d5602 82b410c617589d410deb33f1ff4163d49b22d329ee517442a004965115a46124 fe082be2c5d05675b3ab9a69234851d505db3a3deddb509794b817f5b59a8ab8".split()),
}
# Exact profile-generator outputs from immutable pre-update revision
# 3094c0a69a620780558b535cf6aaf0f91ea66b62, retained for safe upgrades.
_LEGACY_PROFILE_HASHES["implementer"] |= frozenset({"3d393a145c900749c33296550e740bf61af64b91d2b4cf3462cb2c44e1d65195"})
_LEGACY_PROFILE_HASHES["focused-implementer"] |= frozenset({
    "cdced1431108b7b55b022b70e6129ca4b4c298c560a3a972a2f8805474bcff21",
    "d4fef2b7b5e77d027b4d3e0807fdeb3a6bc6d81f3cf8aabf41affce7b912e573",
    "8f6890bfa3ad76b2a0401a04f33a4e7494ea91b3cb266b749f1d72a7cbf8aba7",
})


# Exact prior generator output from immutable 5e6554196d27c4d6bc87c2a8008bd3c37ef01b31:
# roles.py blob 481aba1ef66448238f1b00ff4b58eba3f28f9605 and adapter blob
# 880d5a9753220bcf09f27bc34890e411ccee17c4. Fixed fixtures verify these bytes.
_PHASE_TWO_PROFILE_HASHES = {
    "investigator": "9dced30afe1b03a07b948d4c26b3de970dff9d742f46d1e1b103122fab049454",
    "curator": "9b4f8dca546f9dce5246059bf66c07cdeb78690917be3932220a45d9a1555d17",
    "reasoning-specialist": "99176890683a18228c36fa2d207824c44f85c3f565e874a321a7f911984ce56f",
    "implementer": "b987e6ab3844c51fcfaf715d3bec87d2b1fe6ba26c2e22e41ecfda2ad2f946d1",
    "verifier": "8b1d70c1979319ba6cee33ac5341afa977064b006484f8f1718ba59bc939f419",
    "reviewer": "bbf4f45c69f169aa45e288673c9d2f37ba72d397444ca739aff66f6d9d51c1ba",
}
for _role, _digest in _PHASE_TWO_PROFILE_HASHES.items():
    _LEGACY_PROFILE_HASHES[_role] |= frozenset({_digest})


def _native_role(
    role: str,
    model: str | None = None,
    effort: str | None = None,
    *,
    aliases: tuple[str, ...] = (),
    repo_write: bool = True,
    notices: bool = False,
    write_denial_code: str | None = None,
    write_denial_reason: str | None = None,
    orchestration_metric: str | None = None,
) -> RoleRegistration:
    # ``get`` is intentional: a newly declared role has no historical
    # generated bytes until an independent migration fixture is supplied.
    spec = RoleSpec(
        id=role,
        purpose=_ROLE_PURPOSES.get(role, role.replace("-", " ").capitalize()),
        instructions=_instructions(role) if role in _ROLE_MISSIONS else "",
    )
    binding = CodexExecutionBinding(
        model=model,
        reasoning_effort=effort,
        native_profile=f"thaliris-{role}",
        astra_medium_native_profile=f"thaliris-{role}-astra-medium" if role in {"focused-implementer", "reasoning-specialist"} else None,
        exceptional_native_profile=f"thaliris-{role}-xhigh" if role in {"focused-implementer", "reasoning-specialist"} else None,
        native_aliases=aliases,
        generated_profile=True,
        profile_filename=f"thaliris-{role}.toml",
        repo_write_allowed=repo_write,
        allowed_delegation_targets=frozenset({"investigator"}) if role in _SCANNER_PARENTS else frozenset(),
        controller_control_state_modification_allowed=False,
        legacy_profile_hashes=_LEGACY_PROFILE_HASHES.get(role, frozenset()),
        telemetry_notice=notices,
        write_denial_code=write_denial_code,
        write_denial_reason=write_denial_reason,
        orchestration_metric=orchestration_metric,
    )
    return RoleRegistration(spec, binding)


# This insertion order is the public CLI order.  Native role consumers derive
# their inventories from the values instead of maintaining another role set.
ROLE_REGISTRY: dict[str, RoleRegistration | RoleDefinition | tuple[RoleSpec, CodexExecutionBinding]] = {
    "controller": RoleRegistration(
        RoleSpec(id="controller", purpose="Persistent root Controller", instructions=""),
        CodexExecutionBinding(
            allowed_delegation_targets=frozenset({"investigator", "curator", "reasoning-specialist", "implementer", "focused-implementer", "verifier", "reviewer"}),
            controller_control_state_modification_allowed=True,
        ),
    ),
    "investigator": _native_role("investigator", aliases=("luna", "luna-investigator")),
    "curator": _native_role("curator", aliases=("luna-curator",), notices=True),
    "reasoning-specialist": _native_role("reasoning-specialist", aliases=("sol-high", "reasoning-specialist-sol"), notices=True),
    "implementer": _native_role("implementer", aliases=("terra-implementer",), orchestration_metric="implementer_rounds"),
    "focused-implementer": _native_role("focused-implementer", orchestration_metric="implementer_rounds"),
    "verifier": _native_role(
        "verifier", repo_write=False, notices=True,
        write_denial_code="THALIRIS_VERIFIER_WRITE_BLOCKED",
        write_denial_reason="Verifier must remain an independent non-writing checker.",
    ),
    "reviewer": _native_role(
        "reviewer", aliases=("terra-reviewer",), repo_write=False, notices=True,
        write_denial_code="THALIRIS_REVIEWER_WRITE_BLOCKED",
        write_denial_reason="Reviewer must remain an independent non-writing checker.",
        orchestration_metric="reviewer_rounds",
    ),
}


def _registration(role: str) -> RoleRegistration | None:
    """Normalize one registry entry for the query boundary.

    ``RoleDefinition`` and ``(RoleSpec, CodexExecutionBinding)`` are accepted
    only as compatibility input.  The built-in ordered registry uses
    ``RoleRegistration`` directly, and consumers below never need to know
    which representation supplied an entry.
    """
    value = ROLE_REGISTRY.get(role)
    if isinstance(value, RoleRegistration):
        registration = value
    elif isinstance(value, RoleDefinition):
        registration = RoleRegistration(value.spec, value.binding)
    elif isinstance(value, tuple) and len(value) == 2:
        spec, binding = value
        if isinstance(spec, RoleSpec) and isinstance(binding, CodexExecutionBinding):
            registration = RoleRegistration(spec, binding)
        else:
            return None
    else:
        return None

    if registration.spec.id != role:
        raise ValueError(
            "ROLE_REGISTRY key "
            f"{role!r} must match RoleSpec.id {registration.spec.id!r}"
        )
    if registration.binding.role_id not in ("", role):
        raise ValueError(
            "ROLE_REGISTRY binding role_id "
            f"{registration.binding.role_id!r} must match key {role!r}"
        )
    return registration


def get_role(role: str) -> RoleSpec | None:
    """Return the semantic role spec without accepting native aliases."""
    registration = _registration(role)
    return registration.spec if registration is not None else None


def get_codex_binding(role: str) -> CodexExecutionBinding | None:
    """Return the Codex-only mechanical binding for a semantic role id."""
    registration = _registration(role)
    if registration is None:
        return None
    return registration.binding if registration.binding.role_id else replace(registration.binding, role_id=role)


def resolve_native_profile(native_profile: str) -> RoleSpec | None:
    """Resolve an exact native profile or alias to its semantic role spec."""
    for role in role_choices():
        binding = get_codex_binding(role)
        if binding is not None and native_profile in ({binding.native_profile, binding.astra_medium_native_profile, binding.exceptional_native_profile} | set(binding.native_aliases)):
            return get_role(role)
    return None


def iter_codex_bindings() -> tuple[CodexExecutionBinding, ...]:
    """Return native bindings in canonical registry order."""
    bindings: list[CodexExecutionBinding] = []
    for role in role_choices():
        binding = get_codex_binding(role)
        if binding is not None and binding.native_profile is not None:
            bindings.append(binding)
    return tuple(bindings)


def role_definition(role: str) -> RoleDefinition | None:
    """Compatibility view of a role registration.

    Runtime callers should use ``get_role`` and ``get_codex_binding`` instead.
    """
    registration = _registration(role)
    if registration is None:
        return None
    binding = registration.binding
    return RoleDefinition(
        id=registration.spec.id,
        default_model=binding.model,
        reasoning_effort=binding.reasoning_effort,
        native_profile=binding.native_profile,
        astra_medium_native_profile=binding.astra_medium_native_profile,
        exceptional_native_profile=binding.exceptional_native_profile,
        instructions=registration.spec.instructions,
        repo_write_allowed=binding.repo_write_allowed,
        allowed_delegation_targets=binding.allowed_delegation_targets,
        controller_control_state_modification_allowed=binding.controller_control_state_modification_allowed,
        generated_profile=binding.generated_profile,
        profile_filename=binding.profile_filename,
        legacy_profile_hashes=binding.legacy_profile_hashes,
        native_aliases=binding.native_aliases,
        telemetry_notice=binding.telemetry_notice,
        write_denial_code=binding.write_denial_code,
        write_denial_reason=binding.write_denial_reason,
        orchestration_metric=binding.orchestration_metric,
    )


def role_choices() -> tuple[str, ...]:
    identities: dict[str, str] = {}
    filenames: dict[str, str] = {}
    for role in ROLE_REGISTRY:
        registration = _registration(role)
        if registration is None:
            raise ValueError(f"invalid role registration: {role}")
        binding = registration.binding
        for identity in (binding.native_profile, binding.astra_medium_native_profile, binding.exceptional_native_profile, *binding.native_aliases):
            if identity is None:
                continue
            if identity in identities:
                raise ValueError(f"duplicate native profile or alias: {identity}")
            identities[identity] = role
        for filename in (binding.profile_filename, f"{binding.astra_medium_native_profile}.toml" if binding.astra_medium_native_profile else None, f"{binding.exceptional_native_profile}.toml" if binding.exceptional_native_profile else None):
            if filename is not None:
                if filename in filenames:
                    raise ValueError(f"duplicate profile filename: {filename}")
                filenames[filename] = role
    return tuple(ROLE_REGISTRY)


def native_role_definitions() -> tuple[RoleDefinition, ...]:
    return tuple(
        definition
        for role in role_choices()
        for definition in (role_definition(role),)
        if definition is not None and definition.native_profile is not None
    )


def native_agent_roles() -> dict[str, str]:
    return {
        profile: role
        for role in role_choices()
        for binding in (get_codex_binding(role),)
        if binding is not None and binding.native_profile is not None
        for profile in (binding.native_profile, binding.astra_medium_native_profile, binding.exceptional_native_profile)
        if profile is not None
    }


def native_codex_role_map() -> dict[str, str]:
    values = native_agent_roles()
    for role in role_choices():
        binding = get_codex_binding(role)
        if binding is not None and binding.native_profile is not None:
            values.update({alias: role for alias in binding.native_aliases})
    return values


def native_profile_names() -> frozenset[str]:
    return frozenset(native_agent_roles())


EXECUTION_CONSTRAINTS = ("luna-only",)

# Rename tables for identities persisted in ACTIVE task state (ledger
# reservations, children, frozen contracts). Append-only: map each retired
# name to its current name and never reuse a retired name for something else.
# These are not spawn-time conveniences such as RoleBinding.native_aliases;
# they only keep state written before a rename resolvable after it.
ROLE_ID_ALIASES: dict[str, str] = {}
NATIVE_PROFILE_ALIASES: dict[str, str] = {}
EXECUTION_CONSTRAINT_ALIASES: dict[str, str] = {}


def _follow_alias(table: dict[str, str], value: object) -> object:
    seen: set[str] = set()
    while isinstance(value, str) and value in table and value not in seen:
        seen.add(value)
        value = table[value]
    return value


def canonical_role_id(value: object) -> str | None:
    """Current stable role id for a persisted (possibly renamed) one, else None."""
    value = _follow_alias(ROLE_ID_ALIASES, value)
    return value if isinstance(value, str) and value in role_choices() else None


def canonical_native_profile(value: object) -> str | None:
    """Current native profile name for a persisted (possibly renamed) one, else None."""
    value = _follow_alias(NATIVE_PROFILE_ALIASES, value)
    return value if isinstance(value, str) and value in native_agent_roles() else None


def canonical_execution_constraint(value: object) -> str | None:
    """Current constraint name for a frozen (possibly renamed) one, else None."""
    value = _follow_alias(EXECUTION_CONSTRAINT_ALIASES, value)
    return value if isinstance(value, str) and value in EXECUTION_CONSTRAINTS else None


@dataclass(frozen=True)
class ExecutionConstraintPolicy:
    """Semantic meaning of a frozen execution constraint.

    A constrained task is checked against this policy on the installed
    configuration, never against the bytes some release rendered: regenerated
    profiles that keep the policy pass, an edit that leaves it fails.
    """
    model_family: str
    efforts: frozenset[str]

    def allows_model(self, model: object) -> bool:
        return is_model_family(model, self.model_family)

    def allows(self, model: object, effort: object) -> bool:
        return self.allows_model(model) and isinstance(effort, str) and effort in self.efforts


EXECUTION_CONSTRAINT_POLICIES: dict[str, ExecutionConstraintPolicy] = {
    "luna-only": ExecutionConstraintPolicy(model_family="luna", efforts=frozenset({"high", "xhigh", "max"})),
}


# One model family name in the upstream ``gpt-<major>[.<minor>]-<family>`` slug
# shape. Family tests compare meaning, never one release's literal slug.
_MODEL_FAMILY_SLUG = r"gpt-\d+(?:\.\d+)*-"


def is_model_family(model: object, family: str) -> bool:
    return isinstance(model, str) and re.fullmatch(_MODEL_FAMILY_SLUG + re.escape(family), model) is not None


def is_astra_model(model: object) -> bool:
    """Any Astra release (gpt-6-astra, gpt-6.2-astra, gpt-7-astra, ...).

    Only the Controller may select Astra, under an applicable standing user
    preference for the role or explicit approval for this task. Explicit
    limits and frozen constraints still apply across releases.
    """
    return is_model_family(model, "astra")


# Ordinary high-effort routes and Controller-only profiles share one release.
# A default never grants authorization to select Astra.
ASTRA_DEFAULT_MODEL = "gpt-6.3-astra"
SOL_DEFAULT_MODEL = "gpt-6.2-sol"


def execution_constraint_policy(constraint: str) -> ExecutionConstraintPolicy:
    canonical = canonical_execution_constraint(constraint)
    if canonical is None:
        raise ValueError("UNSUPPORTED_EXECUTION_CONSTRAINT")
    return EXECUTION_CONSTRAINT_POLICIES[canonical]

# Controller routing defaults are deliberately separate from native profile
# model fields. Codex applies a selected role's configured model after the
# spawn call's model arguments, so profiles stay model-free. PreToolUse routing
# supplies omitted values after applicable guards; it carries no role permission,
# delegation, reservation, or lifecycle semantics.
ROLE_MODEL_ROUTING_DEFAULTS: dict[str, tuple[str, str]] = {
    "investigator": (SOL_DEFAULT_MODEL, "high"),
    "implementer": (SOL_DEFAULT_MODEL, "high"),
    "curator": (SOL_DEFAULT_MODEL, "high"),
    "reviewer": (ASTRA_DEFAULT_MODEL, "high"),
    "focused-implementer": (ASTRA_DEFAULT_MODEL, "high"),
    "reasoning-specialist": (ASTRA_DEFAULT_MODEL, "high"),
    "verifier": (SOL_DEFAULT_MODEL, "high"),
}


def agent_profiles(execution_constraint: str | None = None) -> dict[str, tuple[str | None, str | None, str]]:
    if execution_constraint is not None and execution_constraint not in EXECUTION_CONSTRAINTS:
        raise ValueError("UNSUPPORTED_EXECUTION_CONSTRAINT")
    values = {
        binding.profile_filename: (binding.model, binding.reasoning_effort, role)
        for role in role_choices()
        for binding in (get_codex_binding(role),)
        if binding is not None and binding.generated_profile and binding.profile_filename is not None
    }
    if execution_constraint == "luna-only":
        # Semantic identity and privileges stay fixed. Exceptional profiles
        # retain their meaning and are forbidden by this task constraint.
        values = {name: ("gpt-6-luna", "xhigh", role) for name, (_, _, role) in values.items()}
    for binding in iter_codex_bindings():
        if binding.generated_profile and binding.astra_medium_native_profile:
            values[f"{binding.astra_medium_native_profile}.toml"] = (ASTRA_DEFAULT_MODEL, "medium", binding.role_id)
        if binding.generated_profile and binding.exceptional_native_profile:
            values[f"{binding.exceptional_native_profile}.toml"] = (ASTRA_DEFAULT_MODEL, "xhigh", binding.role_id)
    return values


def role_aliases() -> dict[str, str]:
    return native_codex_role_map()


def notice_roles() -> frozenset[str]:
    return frozenset(
        role
        for role in role_choices()
        for binding in (get_codex_binding(role),)
        if binding is not None and binding.native_profile is not None and binding.telemetry_notice
    )


def repo_write_allowed(role: str) -> bool:
    binding = get_codex_binding(role)
    return binding is not None and binding.repo_write_allowed


def delegation_allowed(role: str, target: str) -> bool:
    binding = get_codex_binding(role)
    return binding is not None and (
        role == "controller" and target in native_agent_roles().values()
        or target in binding.allowed_delegation_targets
    )


def control_state_modification_allowed(role: str) -> bool:
    binding = get_codex_binding(role)
    return binding is not None and binding.controller_control_state_modification_allowed


def render_registry_document() -> bytes:
    """Render only mechanical registry facts for the generated role document."""
    lines = [
        "<!-- thaliris-role-registry:v1 -->",
        "# Thaliris Role Registry",
        "",
        "Generated from `thaliris_codex.roles.ROLE_REGISTRY`. Role prompts are canonical in `roles.py`; project routing and mechanical design are documented separately. `thaliris-role-packs.md` is generated from the same role source.",
        "",
        "| Role | Default model | Default reasoning | Native profile | Repo writes | Delegation | Controller-state mutation | Install metadata |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for role in role_choices():
        spec = get_role(role)
        binding = get_codex_binding(role)
        if spec is None or binding is None:
            continue
        profile = binding.native_profile or "(root)"
        effort = binding.reasoning_effort or "(host/task)"
        install = binding.profile_filename or "(not generated)"
        writes = "YES" if binding.repo_write_allowed else "NO"
        delegation = "registered native roles" if role == "controller" else ", ".join(sorted(binding.allowed_delegation_targets)) or "NO"
        control = "YES" if binding.controller_control_state_modification_allowed else "NO"
        lines.append(f"| `{spec.id}` | `{binding.model or '(host/user)'}` | `{effort}` | `{profile}` | {writes} | {delegation} | {control} | `{install}` |")
    lines.extend(["", "Controller-only exceptional native profiles (same stable role IDs; defaults above remain unchanged):", ""])
    for binding in iter_codex_bindings():
        if binding.astra_medium_native_profile:
            lines.append(f"- `{binding.astra_medium_native_profile}` → `{binding.role_id}`: `{ASTRA_DEFAULT_MODEL}`, `medium`; `{binding.astra_medium_native_profile}.toml`.")
        if binding.exceptional_native_profile:
            lines.append(f"- `{binding.exceptional_native_profile}` → `{binding.role_id}`: `{ASTRA_DEFAULT_MODEL}`, `xhigh`; `{binding.exceptional_native_profile}.toml`.")
    return ("\n".join(lines) + "\n").encode("utf-8")
