from __future__ import annotations

import pytest

from workbench.app import app, configure_capability_factory_runtime
from workbench.capability_factory.notebook_bridge import AuthorizedCapabilityExecutionGateway
from workbench.capability_factory.notebook_catalog import CapabilityBindingCatalog
from workbench.capability_factory.dependency_service import DependencyService
from workbench.capability_factory.runtime import (
    CapabilityFactoryRuntime,
    DependencyAdmissionGate,
)


def test_runtime_bootstrap_atomically_installs_server_owned_catalog_and_gateway() -> None:
    catalog = CapabilityBindingCatalog(verifier=lambda _binding: None)
    dependency_service = DependencyService()
    gateway = AuthorizedCapabilityExecutionGateway(
        binding_factory=lambda **_kwargs: None,
        dependency_binding_validator=DependencyAdmissionGate(dependency_service),
    )
    runtime = CapabilityFactoryRuntime(
        authority_id="authority.production",
        catalog=catalog,
        execution_gateway=gateway,
        dependency_service=dependency_service,
    )

    configure_capability_factory_runtime(runtime)
    try:
        assert app.state.capability_factory_runtime is runtime
        assert app.state.notebook_capability_bindings is catalog
        assert app.state.notebook_execution_gateway is gateway
        assert runtime.public_status() == {
            "configured": True,
            "authority_id": "authority.production",
            "catalog_configured": True,
            "execution_gateway_configured": True,
            "dependency_gate_configured": True,
        }
    finally:
        configure_capability_factory_runtime(None)


def test_runtime_rejects_execution_gateway_without_dependency_gate() -> None:
    catalog = CapabilityBindingCatalog(verifier=lambda _binding: None)
    gateway = AuthorizedCapabilityExecutionGateway(binding_factory=lambda **_kwargs: None)

    with pytest.raises(ValueError, match="server-owned dependency gate"):
        CapabilityFactoryRuntime(
            authority_id="authority.production",
            catalog=catalog,
            execution_gateway=gateway,
        )


def test_runtime_bootstrap_rejects_untrusted_runtime_type() -> None:
    with pytest.raises(TypeError, match="CapabilityFactoryRuntime"):
        configure_capability_factory_runtime(object())


def test_local_experimental_bootstrap_requires_explicit_enable() -> None:
    from workbench.app import configure_local_experimental_capability_runtime

    catalog = CapabilityBindingCatalog(verifier=lambda _binding: None)
    dependency_service = DependencyService()

    with pytest.raises(ValueError, match="enable=True"):
        configure_local_experimental_capability_runtime(
            authority_id="authority.local.experimental",
            catalog=catalog,
            dependency_service=dependency_service,
            binding_factory=lambda **_kwargs: None,
            enable=False,
        )


def test_local_experimental_bootstrap_installs_dependency_gated_gateway() -> None:
    from workbench.app import configure_local_experimental_capability_runtime

    class Scanner:
        def verify(self, *, attestation, build):
            raise AssertionError("the bootstrap test must not invoke the scanner")

    catalog = CapabilityBindingCatalog(verifier=lambda _binding: None)
    dependency_service = DependencyService(supply_chain_verifier=Scanner())
    runtime = configure_local_experimental_capability_runtime(
        authority_id="authority.local.experimental",
        catalog=catalog,
        dependency_service=dependency_service,
        binding_factory=lambda **_kwargs: None,
        enable=True,
    )

    try:
        assert app.state.capability_factory_runtime is runtime
        assert runtime.execution_enabled is True
        assert runtime.dependency_service is dependency_service
        assert isinstance(
            runtime.execution_gateway.dependency_binding_validator,
            DependencyAdmissionGate,
        )
    finally:
        configure_capability_factory_runtime(None)


def test_local_experimental_bootstrap_rejects_unconfigured_supply_chain_verifier() -> None:
    """An experimental profile may not merely appear configured without a scanner."""

    from workbench.app import configure_local_experimental_capability_runtime

    with pytest.raises(ValueError, match="supply-chain verifier"):
        configure_local_experimental_capability_runtime(
            authority_id="authority.local.experimental",
            catalog=CapabilityBindingCatalog(verifier=lambda _binding: None),
            dependency_service=DependencyService(),
            binding_factory=lambda **_kwargs: None,
            enable=True,
        )


def test_dependency_admission_gate_forwards_exact_dispatch_bundle() -> None:
    from workbench.capability_factory.dependency_service import DependencyService

    service = DependencyService()
    calls: list[str] = []
    service.assert_execution_bundle = lambda bundle_ref: calls.append(bundle_ref)  # type: ignore[method-assign]
    gate = DependencyAdmissionGate(service)
    binding = type(
        "DispatchBinding",
        (),
        {"intent": type("Intent", (), {"bundle_ref": "a" * 64})()},
    )()

    gate(binding)
    assert calls == ["a" * 64]


def test_deployment_runtime_binds_external_authority_scanner_and_signed_report_source() -> None:
    """The product composes trusted deployment ports without shipping a key."""

    from datetime import datetime, timedelta, timezone

    from workbench.app import (
        app,
        configure_capability_factory_runtime,
        configure_deployment_capability_factory_runtime,
    )
    from workbench.capability_factory.dependency_service import (
        DependencyService,
        SupplyChainVerification,
    )
    from workbench.capability_factory.deployment_authority import (
        AttestationVerificationState,
        AuthenticatedContainmentReportVerifier,
        ExecutionResultAttestationBinding,
    )
    from workbench.custom_capability.contracts import (
        AttestationEnvelope,
        AuthorityTrustSnapshot,
        SCHEMA_VERSION,
    )
    from workbench.native_containment.contracts import ContainmentReport, ContainmentRequest
    from workbench.native_containment.host import CanaryResult
    from test_native_containment_policy import experimental_darwin_policy

    now = datetime(2026, 7, 28, 9, 0, tzinfo=timezone.utc)

    class KeyProvider:
        def verify(self, payload, authentication, *, scheme, key_id, authority_id):
            assert payload
            return (
                authentication == "signed-by-external-provider"
                and scheme == "external-v1"
                and key_id == "external-key"
                and authority_id == "deployment-authority"
            )

    class Authority:
        authority_id = "deployment-authority"

        def authentication_verifier(self):
            return KeyProvider()

        def trust_snapshot(self):
            return AuthorityTrustSnapshot(
                snapshot_id="deployment-snapshot",
                authority_id=self.authority_id,
                allowed_kinds=frozenset({"execution_result"}),
                allowed_key_ids=frozenset({"external-key"}),
                allowed_auth_schemes=frozenset({"external-v1"}),
                valid_from=now - timedelta(minutes=1),
                valid_until=now + timedelta(minutes=5),
            )

        def verification_state(self):
            return AttestationVerificationState(
                now=now,
                minimum_control_sequence=7,
            )

        def verify_capability_binding(self, binding):
            assert binding is not None

    policy = experimental_darwin_policy()
    request = ContainmentRequest(
        request_id="request.deployment",
        attempt_id="attempt.deployment",
        intent_digest="a" * 64,
        input_bundle_ref="b" * 64,
        output_namespace_ref="c" * 64,
        policy_digest=policy.content_digest,
        harness_digest="d" * 64,
    )
    report = ContainmentReport(
        attempt_id=request.attempt_id,
        request_digest=request.content_digest,
        status="completed",
        reason_code="NATIVE_CONTAINMENT_COMPLETED",
        assessment_ref="e" * 64,
        output_bundle_ref="f" * 64,
    )
    attestation_binding = ExecutionResultAttestationBinding(
        operation_id="model.custom",
        backend_subject_id="darwin-seatbelt",
        protocol_digest="1" * 64,
    )

    class SignedReportSource:
        def execution_result_attestation(self, *, report, request, policy, canary, binding):
            assert canary.status == "supported"
            return AttestationEnvelope(
                schema_version=SCHEMA_VERSION,
                attestation_kind="execution_result",
                authority_id="deployment-authority",
                key_id="external-key",
                auth_scheme="external-v1",
                issued_at=now,
                expires_at=now + timedelta(minutes=1),
                nonce="deployment-nonce",
                control_sequence=7,
                claims={
                    "binding": {
                        "intent_digest": request.intent_digest,
                        "attempt_id": request.attempt_id,
                        "input_bundle_digest": request.input_bundle_ref,
                        "operation_id": binding.operation_id,
                        "output_bundle_digest": report.output_bundle_ref,
                        "policy_digest": policy.content_digest,
                        "backend_subject_id": binding.backend_subject_id,
                        "protocol_digest": binding.protocol_digest,
                    },
                    "payload": {"status": report.status},
                },
                authentication="signed-by-external-provider",
            )

    authority = Authority()
    verifier = AuthenticatedContainmentReportVerifier(
        authority=authority,
        source=SignedReportSource(),
        binding=attestation_binding,
    )
    assert len(
        verifier(
            report=report,
            request=request,
            policy=policy,
            canary=CanaryResult(status="supported", reason_code="NATIVE_CONTAINMENT_CANARY_PASSED"),
        )
    ) == 64

    class Scanner:
        def verify(self, *, attestation, build):
            return SupplyChainVerification(
                authority_ref=attestation.authority_ref,
                decision_ref="2" * 64,
                status="passed",
                attestation_ref=attestation.content_digest,
                build_ref=build.content_digest,
                issued_at="2020-01-01T00:00:00Z",
                valid_until="2099-01-01T00:00:00Z",
                advisory_snapshot_ref="3" * 64,
            )

    received = {}

    def binding_factory(*, authority_report_verifier, **kwargs):
        received.update(kwargs)
        received["authority_report_verifier"] = authority_report_verifier
        return object()

    runtime = configure_deployment_capability_factory_runtime(
        authority=authority,
        dependency_service=DependencyService(supply_chain_verifier=Scanner()),
        binding_factory=binding_factory,
        report_attestation_source=SignedReportSource(),
        attestation_binding=attestation_binding,
    )
    try:
        assert runtime.authority_id == "deployment-authority"
        assert runtime.execution_enabled is True
        assert runtime.catalog.__class__.__name__ == "CapabilityBindingCatalog"
        assert runtime.execution_gateway.binding_factory(
            notebook_id="notebook-deployment",
            option_id="option-deployment",
            authorization=object(),
            materialization=object(),
            draft={},
            context=object(),
        ) is not None
        assert isinstance(
            received["authority_report_verifier"],
            AuthenticatedContainmentReportVerifier,
        )
    finally:
        configure_capability_factory_runtime(None)

    with pytest.raises(ValueError, match="supply-chain verifier"):
        configure_deployment_capability_factory_runtime(
            authority=authority,
            dependency_service=DependencyService(),
            binding_factory=binding_factory,
            report_attestation_source=SignedReportSource(),
            attestation_binding=attestation_binding,
        )
