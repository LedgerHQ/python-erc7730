"""
Data model for calldata descriptor instructions.

These model classes represent the exact same data fields that are serialized into TLV structs.
See documentation in https://github.com/LedgerHQ/app-ethereum for specifications of this protocol
"""

from abc import ABC
from enum import IntEnum
from functools import cached_property
from typing import Annotated, Literal, Self

from pydantic import Field, computed_field, model_validator
from pydantic_string_url import HttpUrl

from erc7730.common.pydantic import pydantic_enum_by_name
from erc7730.model.calldata.v1.param import (
    CalldataDescriptorParamV1,
)
from erc7730.model.calldata.v1.struct import (
    CalldataDescriptorStructV1,
)
from erc7730.model.calldata.v1.value import CalldataDescriptorMapSourceV1, CalldataDescriptorValuePathV1
from erc7730.model.resolved.v2.metadata import OracleDefinition
from erc7730.model.types import Address, HexStr, ScalarType, Selector

CalldataDescriptorInstructionHex = Annotated[
    HexStr,
    Field(
        title="Serialized TLV instruction payload",
        description="Serialized, hex encoded TLV payload.",
        min_length=8,
        max_length=32768,
    ),
]

CalldataDescriptorInstructionProtobuf = Annotated[
    HexStr,
    Field(
        title="Serialized production signature payload",
        description="Serialized, hex encoded Protobuf payload used for production signature.",
        min_length=8,
        max_length=32768,
    ),
]


# maximum number of CONSTRAINT tags per FIELD struct, as documented in app-ethereum
MAX_FIELD_CONSTRAINTS = 5

# maximum size of a MAP_ENTRY key or value (MAP_ENTRY_MAX_KEY_SIZE / MAP_ENTRY_MAX_VALUE_SIZE in app-ethereum)
MAX_MAP_ENTRY_SIZE = 255


@pydantic_enum_by_name
class CalldataDescriptorFieldVisibilityV1(IntEnum):
    """
    Visibility of a calldata field (``VisibleType`` in the FIELD struct).

    ``MUST_BE`` and ``IF_NOT_IN`` require at least one constraint value; the device rejects the
    transaction when a ``MUST_BE`` value matches no constraint.
    """

    ALWAYS = 0x00
    MUST_BE = 0x01
    IF_NOT_IN = 0x02


def _validate_operation_context(
    selector: str | None,
    chain_id: int | None,
    address: str | None,
    domain_separator: str | None,
    primary_type_hash: str | None,
) -> None:
    """
    Check an ENUM_VALUE / MAP_ENTRY is bound to exactly one kind of operation: a transaction (selector), or an EIP-712
    message (domain separator and primary type hash). The device refuses a struct with tags of both, or of none.
    """
    if selector is not None:
        if chain_id is None or address is None:
            raise ValueError("A chain id and a contract address are required with a selector.")
        if domain_separator is not None or primary_type_hash is not None:
            raise ValueError("A selector cannot be combined with a domain separator or a primary type hash.")
    elif domain_separator is None or primary_type_hash is None:
        raise ValueError("Either a selector, or both a domain separator and a primary type hash, are required.")


# extra must be ignored because of descriptor computed field
class CalldataDescriptorInstructionBaseV1(CalldataDescriptorStructV1, ABC, extra="ignore"):
    """Base class for calldata descriptor instructions."""


class CalldataDescriptorInstructionTransactionInfoBaseV1(CalldataDescriptorInstructionBaseV1, ABC):
    """
    Common fields for the TRANSACTION_INFO / EIP712_MESSAGE_INFO structs.

    These two structs are the OPERATION_INFO structure of the Ethereum app in two contexts: they share every tag but
    the ones identifying the operation (CHAIN_ID, CONTRACT_ADDR and SELECTOR for a transaction, DOMAIN_SEPARATOR and
    PRIMARY_TYPE_HASH for an EIP-712 message).
    """

    version: Literal[1] = Field(
        default=1,
        title="Struct version",
        description="Version of the struct",
    )

    hash: str = Field(
        title="Structs hash",
        description="Hash of all the FIELD structs",
        pattern=r"^[a-f0-9]+$",
        min_length=64,
        max_length=64,
    )

    operation_type: str = Field(
        title="Operation type",
        description="Displayed in review first screens",
        min_length=1,
        # No max_length, may be truncated by Ethereum app
    )

    creator_name: str | None = Field(
        default=None,
        title="Creator name",
        description="Displayed in review first screens",
        min_length=1,
        # No max_length, may be truncated by Ethereum app
    )

    creator_legal_name: str | None = Field(
        default=None,
        title="Creator legal name",
        description="Displayed in review first screens",
        min_length=1,
        # No max_length, may be truncated by Ethereum app
    )

    creator_url: HttpUrl | None = Field(
        default=None,
        title="Creator URL",
        description="Displayed in review first screens",
        min_length=1,
        # No max_length, may be truncated by Ethereum app
    )

    contract_name: str | None = Field(
        default=None,
        title="Contract name",
        description="Displayed in review first screens",
        min_length=1,
        # No max_length, may be truncated by Ethereum app
    )

    deploy_date: str | None = Field(
        default=None,
        title="Deploy date",
        description="Displayed in review first screens",
    )


class CalldataDescriptorInstructionTransactionInfoV1(CalldataDescriptorInstructionTransactionInfoBaseV1):
    """Instruction descriptor for the TRANSACTION_INFO struct."""

    chain_id: int = Field(
        title="Chain ID",
        description="The contract deployment EIP-155 chain id.",
        ge=1,
    )

    address: Address = Field(
        title="Contract address",
        description="The contract deployment address.",
    )

    selector: Selector = Field(
        title="Function selector",
        description="The 4-bytes function selector this descriptor applies to.",
    )

    @computed_field(title="Descriptor", description="Hex encoded TRANSACTION_INFO TLV struct")  # type: ignore[misc]
    @cached_property
    def descriptor(self) -> CalldataDescriptorInstructionHex:
        from erc7730.convert.calldata.v1.tlv import (
            tlv_transaction_info,
        )

        return tlv_transaction_info(self).hex()


class CalldataDescriptorInstructionEIP712MessageInfoV1(CalldataDescriptorInstructionTransactionInfoBaseV1):
    """
    Instruction descriptor for the EIP712_MESSAGE_INFO struct.

    The OPERATION_INFO structure in the context of an EIP-712 message: it is bound to the message by its domain
    separator and primary type hash, and carries neither chain id, contract address nor selector on the wire (they
    are only kept as metadata of the deployment the domain separator was computed for). Referred to as "EIP712 v2" in
    the Ethereum app specifications.
    """

    chain_id: int | None = Field(
        default=None,
        title="Chain ID",
        description="The contract deployment EIP-155 chain id (metadata only, not part of the struct).",
        ge=1,
    )

    address: Address | None = Field(
        default=None,
        title="Contract address",
        description="The verifying contract address (metadata only, not part of the struct).",
    )

    domain_separator: HexStr = Field(
        title="Domain separator",
        description="hashStruct(domain) of the EIP-712 message domain.",
        min_length=66,
        max_length=66,
    )

    primary_type_hash: HexStr = Field(
        title="Primary type hash",
        description="keccak256(encodeType(primaryType)) of the EIP-712 message primary type.",
        min_length=66,
        max_length=66,
    )

    @computed_field(title="Descriptor", description="Hex encoded EIP712_MESSAGE_INFO TLV struct")  # type: ignore[misc]
    @cached_property
    def descriptor(self) -> CalldataDescriptorInstructionHex:
        from erc7730.convert.calldata.v1.tlv import (
            tlv_eip712_message_info,
        )

        return tlv_eip712_message_info(self).hex()


class CalldataDescriptorInstructionEnumValueV1(CalldataDescriptorInstructionBaseV1):
    """Instruction descriptor for the ENUM_VALUE struct."""

    version: Literal[1] = Field(
        default=1,
        title="Struct version",
        description="Version of the ENUM struct",
    )

    chain_id: int | None = Field(
        default=None,
        title="Chain ID",
        description="The contract deployment EIP-155 chain id (required for transactions).",
        ge=1,
    )

    address: Address | None = Field(
        default=None,
        title="Contract address",
        description="The contract deployment address (required for transactions).",
    )

    selector: Selector | None = Field(
        default=None,
        title="Function selector",
        description="The 4-bytes function selector this descriptor applies to (transactions only).",
    )

    domain_separator: HexStr | None = Field(
        default=None,
        title="Domain separator",
        description="hashStruct(domain) of the EIP-712 message this descriptor applies to (EIP-712 messages only).",
        min_length=66,
        max_length=66,
    )

    primary_type_hash: HexStr | None = Field(
        default=None,
        title="Primary type hash",
        description="keccak256(encodeType(primaryType)) of the EIP-712 message this descriptor applies to (EIP-712 "
        "messages only).",
        min_length=66,
        max_length=66,
    )

    @model_validator(mode="after")
    def _validate_context(self) -> Self:
        _validate_operation_context(
            self.selector, self.chain_id, self.address, self.domain_separator, self.primary_type_hash
        )
        return self

    enum_id: str = Field(
        title="Source enum identifier",
        description="Source identifier of the enum (to differentiate multiple enums in one contract)",
    )

    id: int = Field(
        title="Enum identifier",
        description="Identifier of the enum (to differentiate multiple enums in one contract)",
        ge=0,
        le=255,
    )

    value: int = Field(
        title="Enum entry value",
        description="Identifier of this specific entry (ordinal of the entry, type agnostic)",
        ge=0,
        le=255,
    )

    name: str = Field(
        title="Enum entry name",
        description="Enum display name (ASCII)",
        min_length=1,
        # No max_length, may be truncated by Ethereum app
    )

    @computed_field(title="Descriptor", description="Hex encoded ENUM TLV struct")  # type: ignore[misc]
    @cached_property
    def descriptor(self) -> CalldataDescriptorInstructionHex:
        from erc7730.convert.calldata.v1.tlv import tlv_enum_value

        return tlv_enum_value(self).hex()


class CalldataDescriptorInstructionMapEntryV1(CalldataDescriptorInstructionBaseV1):
    """
    Instruction descriptor for the MAP_ENTRY struct.

    One struct is emitted per key of a map looked up by the device (see MAP_REF values). The wallet only provides the
    entry matching the key read from the transaction, after it has been signed with the calldata key.

    Entries generated from a descriptor are static: their source is always CAL, and they carry no challenge (entries of
    the Trust Service are generated when the operation is signed, not from the descriptor).
    """

    version: Literal[1] = Field(
        default=1,
        title="Struct version",
        description="Version of the MAP_ENTRY struct",
    )

    chain_id: int | None = Field(
        default=None,
        title="Chain ID",
        description="The contract deployment EIP-155 chain id (required for transactions).",
        ge=1,
    )

    address: Address | None = Field(
        default=None,
        title="Contract address",
        description="The contract deployment address (required for transactions).",
    )

    selector: Selector | None = Field(
        default=None,
        title="Function selector",
        description="The 4-bytes function selector this descriptor applies to (transactions only).",
    )

    domain_separator: HexStr | None = Field(
        default=None,
        title="Domain separator",
        description="hashStruct(domain) of the EIP-712 message this descriptor applies to (EIP-712 messages only).",
        min_length=66,
        max_length=66,
    )

    primary_type_hash: HexStr | None = Field(
        default=None,
        title="Primary type hash",
        description="keccak256(encodeType(primaryType)) of the EIP-712 message this descriptor applies to (EIP-712 "
        "messages only).",
        min_length=66,
        max_length=66,
    )

    @model_validator(mode="after")
    def _validate_context(self) -> Self:
        _validate_operation_context(
            self.selector, self.chain_id, self.address, self.domain_separator, self.primary_type_hash
        )
        return self

    map: str = Field(
        title="Source map reference",
        description="Path of the map in the source descriptor.",
    )

    id: int = Field(
        title="Map identifier",
        description="Identifier of the map (to differentiate multiple maps in one contract)",
        ge=0,
        le=255,
    )

    key_source: str = Field(
        title="Source map key",
        description="The map key, as written in the source descriptor.",
    )

    key: HexStr = Field(
        title="Map key",
        description="The map key, encoded as the device reads it from the transaction (raw bytes, hex encoded).",
    )

    value_source: ScalarType = Field(
        title="Source map value",
        description="The map value, as written in the source descriptor.",
    )

    value: HexStr = Field(
        title="Map value",
        description="The map value, encoded for the device (raw bytes, hex encoded).",
    )

    source: CalldataDescriptorMapSourceV1 = Field(
        default=CalldataDescriptorMapSourceV1.CAL,
        title="Map source",
        description="Signer of the entry: static entries generated from a descriptor are signed by CAL.",
    )

    @model_validator(mode="after")
    def _validate_source(self) -> Self:
        if self.source != CalldataDescriptorMapSourceV1.CAL:
            raise ValueError("Map entries generated from a descriptor are static entries, signed by CAL.")
        return self

    @model_validator(mode="after")
    def _validate_sizes(self) -> Self:
        # key and value are copied into fixed size buffers by the device (MAP_ENTRY_MAX_KEY_SIZE,
        # MAP_ENTRY_MAX_VALUE_SIZE), and an empty one is rejected
        for name, payload in (("key", self.key), ("value", self.value)):
            digits = payload.removeprefix("0x")
            if len(digits) % 2 != 0:
                raise ValueError(f"Map entry {name} must be whole bytes, got {len(digits)} hex digits.")
            if not 1 <= len(digits) // 2 <= MAX_MAP_ENTRY_SIZE:
                raise ValueError(f"Map entry {name} must be 1 to {MAX_MAP_ENTRY_SIZE} bytes, got {len(digits) // 2}.")
        return self

    @computed_field(title="Descriptor", description="Hex encoded MAP_ENTRY TLV struct")  # type: ignore[misc]
    @cached_property
    def descriptor(self) -> CalldataDescriptorInstructionHex:
        from erc7730.convert.calldata.v1.tlv import tlv_map_entry

        return tlv_map_entry(self).hex()


class CalldataDescriptorOracleV1(CalldataDescriptorInstructionBaseV1):
    """
    An oracle looked up by the device (Ledger extension): what the Trust Service needs to resolve a field value and
    build the MAP_ENTRY the device looks up for it.

    This is not a TLV struct: the MAP_ENTRY is only known when the operation is signed. The Trust Service builds it
    with the operation tags, ID and source below, the KEY read from the operation (encoded as for a static map, see
    ``erc7730.convert.calldata.v1.map``), the VALUE it resolves, and the CHALLENGE of the device. It signs it with its
    trusted name key (see ``tlv_oracle_map_entry``).
    """

    version: Literal[1] = Field(
        default=1,
        title="Struct version",
        description="Version of the MAP_ENTRY struct to build",
    )

    chain_id: int | None = Field(
        default=None,
        title="Chain ID",
        description="The contract deployment EIP-155 chain id (required for transactions).",
        ge=1,
    )

    address: Address | None = Field(
        default=None,
        title="Contract address",
        description="The contract deployment address (required for transactions).",
    )

    selector: Selector | None = Field(
        default=None,
        title="Function selector",
        description="The 4-bytes function selector this descriptor applies to (transactions only).",
    )

    domain_separator: HexStr | None = Field(
        default=None,
        title="Domain separator",
        description="hashStruct(domain) of the EIP-712 message this descriptor applies to (EIP-712 messages only).",
        min_length=66,
        max_length=66,
    )

    primary_type_hash: HexStr | None = Field(
        default=None,
        title="Primary type hash",
        description="keccak256(encodeType(primaryType)) of the EIP-712 message this descriptor applies to (EIP-712 "
        "messages only).",
        min_length=66,
        max_length=66,
    )

    @model_validator(mode="after")
    def _validate_context(self) -> Self:
        _validate_operation_context(
            self.selector, self.chain_id, self.address, self.domain_separator, self.primary_type_hash
        )
        return self

    ref: str = Field(
        title="Source oracle reference",
        description="Path of the oracle in the source descriptor.",
    )

    oracle: OracleDefinition = Field(
        title="Oracle",
        description="The oracle resolving the value.",
    )

    id: int = Field(
        title="Map identifier",
        description="Identifier of the MAP_ENTRY to build, as referenced by the MAP_REF of the field",
        ge=0,
        le=255,
    )

    key: CalldataDescriptorValuePathV1 = Field(
        title="Key",
        description="Value of the operation the device reads the key from, which is the identifier the oracle resolves",
    )

    source: CalldataDescriptorMapSourceV1 = Field(
        default=CalldataDescriptorMapSourceV1.TRUST_SERVICE,
        title="Map source",
        description="Signer of the MAP_ENTRY to build: the Trust Service.",
    )

    @model_validator(mode="after")
    def _validate_source(self) -> Self:
        if self.source != CalldataDescriptorMapSourceV1.TRUST_SERVICE:
            raise ValueError("Oracle map entries are resolved and signed by the Trust Service.")
        return self


class CalldataDescriptorInstructionFieldV1(CalldataDescriptorInstructionBaseV1):
    """Instruction descriptor for the FIELD struct."""

    version: Literal[1] = Field(
        default=1,
        title="Struct version",
        description="Version of the FIELD struct",
    )

    name: str = Field(
        title="Field name",
        description="Field display name (ASCII)",
        min_length=1,
        # No max_length, may be truncated by Ethereum app
    )

    param: CalldataDescriptorParamV1 = Field(
        title="Field parameter",
        description="Parameter of the field",
    )

    visibility: CalldataDescriptorFieldVisibilityV1 = Field(
        default=CalldataDescriptorFieldVisibilityV1.ALWAYS,
        title="Field visibility",
        description="Whether the field is displayed, and whether its value is constrained",
    )

    constraints: list[HexStr] | None = Field(
        default=None,
        title="Field value constraints",
        description="Constraint values (raw bytes, hex encoded) checked against the field value, "
        "with OR semantics. Only meaningful when visibility is MUST_BE or IF_NOT_IN.",
    )

    @model_validator(mode="after")
    def _validate_constraints(self) -> Self:
        constraints = self.constraints or []
        if self.visibility is CalldataDescriptorFieldVisibilityV1.ALWAYS:
            if constraints:
                raise ValueError("Constraints are only allowed with MUST_BE or IF_NOT_IN visibility.")
            return self
        if not constraints:
            raise ValueError(f"Visibility {self.visibility.name} requires at least one constraint.")
        if len(constraints) > MAX_FIELD_CONSTRAINTS:
            raise ValueError(f"At most {MAX_FIELD_CONSTRAINTS} constraints are allowed, got {len(constraints)}.")
        for constraint in constraints:
            # a constraint is a byte array, and an odd number of digits would only fail later when
            # the TLV payload is serialized
            digits = constraint.removeprefix("0x")
            if len(digits) % 2 != 0:
                raise ValueError(f"Constraint value must be whole bytes, got {len(digits)} hex digits.")
            # size is encoded on a single byte by the device, and an empty value is rejected
            size = len(digits) // 2
            if not 1 <= size <= 255:
                raise ValueError(f"Constraint value must be 1 to 255 bytes, got {size}.")
        return self

    @computed_field(title="Descriptor", description="Hex encoded FIELD TLV struct")  # type: ignore[misc]
    @cached_property
    def descriptor(self) -> CalldataDescriptorInstructionHex:
        from erc7730.convert.calldata.v1.tlv import tlv_field

        return tlv_field(self).hex()
