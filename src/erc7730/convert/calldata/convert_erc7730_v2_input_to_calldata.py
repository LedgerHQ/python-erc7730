"""
Conversion of v2 ERC-7730 input descriptors to calldata descriptors.

In v2, the ABI is no longer embedded in the contract context. Instead, the display.formats keys are
human-readable ABI signatures (e.g., "cooldownShares(uint256 shares)") from which Function objects
can be parsed and selectors computed. This module provides the v2-specific entry point and conversion
logic.
"""

import hashlib
from typing import Any, cast

from pydantic import BaseModel
from pydantic_string_url import HttpUrl

from erc7730.common.abi import (
    ABIDataType,
    parse_signature,
    reduce_signature,
    signature_to_selector,
)
from erc7730.common.binary import from_hex
from erc7730.common.ledger import ledger_network_id
from erc7730.common.options import first_not_none
from erc7730.common.output import ConsoleOutputAdder, ListOutputAdder, OutputAdder, exception_to_output
from erc7730.convert.calldata.v1.abi import function_to_abi_tree
from erc7730.convert.calldata.v1.eip712_path import convert_eip712_data_path
from erc7730.convert.calldata.v1.eip712_schema import (
    EIP712DomainBinding,
    ReconstructedSchema,
    bind_domain,
    compute_domain_separator,
    reconstruct_schema,
)
from erc7730.convert.calldata.v1.enum import convert_enums
from erc7730.convert.calldata.v1.map import MapEntries
from erc7730.convert.calldata.v1.path import (
    DataPathConverter,
    convert_container_path,
    convert_data_path,
)
from erc7730.convert.resolved.v2.convert_erc7730_input_to_resolved import (
    ERC7730InputToResolved,
)
from erc7730.convert.resolved.v2.values import encode_value, is_deployment_key, lookup_map_value
from erc7730.model.abi import Function
from erc7730.model.calldata.descriptor import (
    CalldataDescriptor,
    CalldataDescriptorEIP712V1,
    CalldataDescriptorV1,
)
from erc7730.model.calldata.types import TrustedNameSource, TrustedNameType
from erc7730.model.calldata.v1.eip712 import (
    CalldataDescriptorInstructionEIP712SchemaV1,
)
from erc7730.model.calldata.v1.instruction import (
    MAX_FIELD_CONSTRAINTS,
    CalldataDescriptorFieldVisibilityV1,
    CalldataDescriptorInstructionEIP712MessageInfoV1,
    CalldataDescriptorInstructionFieldV1,
    CalldataDescriptorInstructionTransactionInfoV1,
)
from erc7730.model.calldata.v1.param import (
    CalldataDescriptorDateType,
    CalldataDescriptorParamAmountV1,
    CalldataDescriptorParamCalldataV1,
    CalldataDescriptorParamDatetimeV1,
    CalldataDescriptorParamDurationV1,
    CalldataDescriptorParamEnumV1,
    CalldataDescriptorParamNetworkV1,
    CalldataDescriptorParamNFTV1,
    CalldataDescriptorParamRawV1,
    CalldataDescriptorParamTokenAmountV1,
    CalldataDescriptorParamTokenV1,
    CalldataDescriptorParamTrustedNameV1,
    CalldataDescriptorParamUnitV1,
    CalldataDescriptorParamV1,
)
from erc7730.model.calldata.v1.value import (
    CalldataDescriptorContainerPathV1,
    CalldataDescriptorContainerPathValueV1,
    CalldataDescriptorDataPathV1,
    CalldataDescriptorEIP712PathV1,
    CalldataDescriptorPathElementLeafV1,
    CalldataDescriptorPathLeafType,
    CalldataDescriptorTypeFamily,
    CalldataDescriptorValueConstantV1,
    CalldataDescriptorValuePathV1,
    CalldataDescriptorValueV1,
)
from erc7730.model.display import AddressNameType
from erc7730.model.input.v2.context import InputContractContext, InputEIP712Context
from erc7730.model.input.v2.descriptor import InputERC7730Descriptor
from erc7730.model.input.v2.format import DateEncoding, FieldFormat
from erc7730.model.paths import ContainerField, ContainerPath, DataPath
from erc7730.model.paths.path_parser import to_path
from erc7730.model.resolved.display import ResolvedValueConstant, ResolvedValuePath
from erc7730.model.resolved.v2.context import (
    ResolvedContractContext,
    ResolvedDeployment,
    ResolvedDomain,
    ResolvedEIP712Context,
)
from erc7730.model.resolved.v2.descriptor import ResolvedERC7730Descriptor
from erc7730.model.resolved.v2.display import (
    ResolvedCallDataParameters,
    ResolvedFieldDescription,
    ResolvedFieldGroup,
    ResolvedFormat,
    ResolvedNftNameParameters,
    ResolvedOracleParameters,
    ResolvedValueMap,
    ResolvedVisibilityConditions,
)
from erc7730.model.types import Address, HexStr, ScalarType, Selector

# size of a calldata chunk (CALLDATA_CHUNK_SIZE in app-ethereum): the device reads a static ABI leaf
# as a whole chunk, so a static value is always compared on that many bytes
CALLDATA_CHUNK_SIZE = 32

# length of an EVM address (ADDRESS_LENGTH in app-ethereum)
ADDRESS_LENGTH = 20

# length of a domain separator (keccak256 hash)
DOMAIN_SEPARATOR_LENGTH = 32


def _describe(input_descriptor: InputERC7730Descriptor, source: HttpUrl | None) -> str:
    """Name a descriptor in a diagnostic.

    ``source`` is optional and is None for a local file, which is the usual case for the CLI,
    so fall back to what the descriptor calls itself -- the same identifier the converted
    output carries as its contract name.

    :param input_descriptor: descriptor being converted
    :param source: source URL, if one was supplied
    :return: the most specific identifier available
    """
    name = input_descriptor.metadata.contractName or getattr(input_descriptor.context, "id", None)
    if name is not None and source is not None:
        return f"{name} ({source})"
    return str(name or source or "<unidentified>")


def erc7730_v2_descriptor_to_calldata_descriptors(
    input_descriptor: InputERC7730Descriptor,
    source: HttpUrl | None = None,
    chain_id: int | None = None,
    out: OutputAdder | None = None,
) -> list[CalldataDescriptor]:
    """
    Generate output calldata descriptors from a v2 input ERC-7730 descriptor with contract context.

    If descriptor is invalid, an empty list is returned. If the descriptor is partially invalid, a partial list is
    returned. Errors are reported to the error handler.

    :param input_descriptor: deserialized v2 input ERC-7730 descriptor
    :param source: source of the descriptor file
    :param chain_id: if set, only emit calldata descriptors for given chain IDs
    :param out: error handler, defaults to printing errors to the console
    :return: output calldata descriptors (1 per chain + selector)
    """
    out = ConsoleOutputAdder() if out is None else out

    try:
        if isinstance(input_descriptor.context, InputEIP712Context):
            return _convert_eip712_descriptors(input_descriptor, source, chain_id, out)

        if not isinstance(input_descriptor.context, InputContractContext):
            return []

        # Parse format keys (human-readable ABI signatures) into Function objects
        abis: dict[Selector, Function] = {}
        for format_key in input_descriptor.display.formats:
            if format_key.startswith("0x"):
                out.warning(f"Format key '{format_key}' is already a selector, cannot reconstruct ABI - skipping")
                continue
            try:
                func = parse_signature(format_key)
                reduced = reduce_signature(format_key)
                selector = Selector(signature_to_selector(reduced))
                abis[selector] = func
            except ValueError as e:
                out.warning(f"Failed to parse format key '{format_key}': {e}")
                continue

        if not abis:
            out.warning("No valid function signatures found in display.formats keys")
            return []

        # Check chain_id filter against deployments
        if chain_id is not None:
            deployment_chain_ids = {d.chainId for d in input_descriptor.context.contract.deployments}
            if chain_id not in deployment_chain_ids:
                return []

        # Resolve the v2 descriptor
        if (resolved_descriptor := ERC7730InputToResolved().convert(input_descriptor, out)) is None:
            return []

        context = cast(ResolvedContractContext, resolved_descriptor.context)

        output_descriptors: list[CalldataDescriptor] = []

        for deployment in context.contract.deployments:
            if chain_id is not None and chain_id != deployment.chainId:
                continue

            if ledger_network_id(deployment.chainId) is None:
                out.warning(f"Chain id {deployment.chainId} is not known, skipping it")
                continue

            for selector, format in resolved_descriptor.display.formats.items():
                if (abi := abis.get(selector)) is None:
                    out.error(
                        title="Invalid selector",
                        message=f"Selector {selector} not found in parsed ABI signatures.",
                    )
                    continue

                descriptor = _convert_v2_selector(
                    descriptor=resolved_descriptor,
                    deployment=deployment,
                    selector=selector,
                    format=format,
                    abi=abi,
                    source=source,
                    out=out,
                )

                if descriptor is not None:
                    output_descriptors.append(descriptor)

        return output_descriptors

    except Exception as e:
        out.warning(f"Error processing v2 ERC-7730 descriptor {_describe(input_descriptor, source)}, skipping it")
        exception_to_output(e, out)

    return []


def _convert_v2_selector(
    descriptor: ResolvedERC7730Descriptor,
    deployment: ResolvedDeployment,
    selector: Selector,
    format: ResolvedFormat,
    abi: Function,
    source: HttpUrl | None,
    out: OutputAdder,
) -> CalldataDescriptor | None:
    """
    Generate output calldata descriptor for a single v2 selector.

    :param descriptor: resolved v2 source ERC-7730 descriptor
    :param deployment: chain id / contract address for which the descriptor is generated
    :param selector: function selector
    :param format: v2 resolved format for the selector
    :param abi: parsed ABI Function from format key signature
    :param source: source of the descriptor file
    :param out: error handler
    :return: output calldata descriptor or None if invalid
    """
    abi_tree = function_to_abi_tree(abi)

    def convert_path(data_path: DataPath, out: OutputAdder) -> CalldataDescriptorValuePathV1 | None:
        return convert_data_path(data_path, abi_tree, out)

    creator_legal_name: str | None = None
    creator_url: str | None = None
    deploy_date: str | None = None
    if descriptor.metadata.info is not None:
        creator_legal_name = descriptor.metadata.owner
        creator_url = str(descriptor.metadata.info.url) if descriptor.metadata.info.url else None
        deploy_date = (
            descriptor.metadata.info.deploymentDate.strftime("%Y-%m-%dT%H:%M:%SZ")
            if descriptor.metadata.info.deploymentDate
            else None
        )

    enums = convert_enums(deployment.chainId, deployment.address, descriptor.metadata.enums, selector=selector)
    enums_by_id = {enum.enum_id: enum.id for enum in enums}
    maps = MapEntries(deployment.chainId, deployment.address, selector)

    fields: list[CalldataDescriptorInstructionFieldV1] = []
    for input_field in format.fields:
        if (
            output_fields := _convert_v2_field(
                convert_path=convert_path, field=input_field, enums=enums_by_id, maps=maps, out=out
            )
        ) is None:
            return None
        fields.extend(output_fields)

    hash = hashlib.sha3_256()
    for field in fields:
        hash.update(from_hex(field.descriptor))

    transaction_info = CalldataDescriptorInstructionTransactionInfoV1(
        chain_id=deployment.chainId,
        address=deployment.address,
        selector=selector,
        hash=hash.digest().hex(),
        operation_type=first_not_none(format.intent, format.id, selector),  # type:ignore
        creator_name=descriptor.metadata.owner,
        creator_legal_name=creator_legal_name,
        creator_url=creator_url,
        contract_name=descriptor.metadata.contractName or descriptor.context.id,
        deploy_date=deploy_date,
    )

    return CalldataDescriptorV1(
        source=source,
        network=cast(str, ledger_network_id(deployment.chainId)),
        chain_id=deployment.chainId,
        address=deployment.address,
        selector=selector,
        transaction_info=transaction_info,
        enums=enums,
        maps=maps.entries,
        oracles=maps.oracles,
        fields=fields,
    )


# --- V2 field conversion ---


def _convert_v2_field(
    convert_path: DataPathConverter,
    field: ResolvedFieldDescription | ResolvedFieldGroup,
    enums: dict[str, int],
    maps: MapEntries,
    out: OutputAdder,
) -> list[CalldataDescriptorInstructionFieldV1] | None:
    """
    Convert a v2 resolved field to calldata descriptor field instructions.

    Fields with ``visible == "never"`` are skipped — they correspond to v1 ``excluded`` fields
    that were never included in calldata output.

    Conditional visibility rules are mapped onto the FIELD struct ``VISIBLE`` / ``CONSTRAINT`` tags:
    ``mustMatch`` becomes ``MUST_BE`` (the device rejects the transaction when the value matches no
    constraint) and ``ifNotIn`` becomes ``IF_NOT_IN`` (the field is displayed only when its value
    matches no constraint). Only the ``RAW`` and ``TRUSTED_NAME`` parameter types honour these tags,
    so they are rejected on any other format rather than emitted and ignored by the device.

    :param convert_path: strategy converting a resolved data path to a calldata value (ABI or EIP-712 navigation)
    :param field: v2 resolved field
    :param enums: mapping of source descriptor enum ids to calldata descriptor enum ids
    :param maps: device side maps of the descriptor, map lookups are registered in it
    :param out: error handler
    :return: 1 or more calldata field instructions, or None on error
    """
    if isinstance(field, ResolvedFieldDescription):
        # Skip hidden fields (v2 equivalent of v1 "excluded" fields)
        if field.visible == "never":
            return []

        visibility = CalldataDescriptorFieldVisibilityV1.ALWAYS
        condition_values: list[ScalarType | None] | None = None
        if isinstance(field.visible, ResolvedVisibilityConditions):
            if field.visible.mustMatch is not None:
                visibility = CalldataDescriptorFieldVisibilityV1.MUST_BE
                condition_values = field.visible.mustMatch
            else:
                visibility = CalldataDescriptorFieldVisibilityV1.IF_NOT_IN
                condition_values = field.visible.ifNotIn

        # A mustMatch field is never displayed, so the descriptor is allowed to omit its label, but
        # the FIELD struct still requires a NAME tag.
        if (name := field.label) is None:
            if visibility is not CalldataDescriptorFieldVisibilityV1.MUST_BE:
                return out.error(
                    title="Missing field label",
                    message="Field label is mandatory for calldata conversion.",
                )
            name = field.id or "constraint"

        if (
            param := _convert_v2_param(convert_path=convert_path, field=field, enums=enums, maps=maps, out=out)
        ) is None:
            return None

        # Constraints are compared by the parameter formatter, so they are encoded against the type
        # of the value that formatter reads, not against the JSON type used in the descriptor.
        constraints: list[str] | None = None
        if condition_values is not None:
            match param:
                case CalldataDescriptorParamTrustedNameV1():
                    # the device resolves the value to an address before comparing (it compares the
                    # address, not the resolved name), whatever the ABI type of the field
                    type_family = CalldataDescriptorTypeFamily.ADDRESS
                    type_size: int | None = ADDRESS_LENGTH
                    value_width: int | None = ADDRESS_LENGTH
                case CalldataDescriptorParamRawV1():
                    type_family = param.value.type_family
                    type_size = param.value.type_size
                    value_width = _constrained_value_width(param.value)
                case _:
                    # Only format_param_raw and format_param_trusted_name read FIELD->VISIBLE in
                    # app-ethereum (see format_field): every other formatter ignores the tag, so the
                    # field would still be displayed and a mustMatch would not be enforced at all.
                    return out.error(
                        title="Unsupported visibility conditions",
                        message=f"""Visibility conditions are only supported on "raw" and "addressName" fields, """
                        f"""the device ignores them on "{field.format}" fields.""",
                    )
            if (
                constraints := _convert_v2_constraints(
                    values=condition_values,
                    type_family=type_family,
                    type_size=type_size,
                    value_width=value_width,
                    out=out,
                )
            ) is None:
                return None
            if (
                isinstance(param.value, CalldataDescriptorValuePathV1)
                and isinstance(param.value.binary_path, CalldataDescriptorEIP712PathV1)
                and (constraints := _normalize_eip712_constraints(constraints, type_family, param.value.type_size, out))
                is None
            ):
                return None

        return [
            CalldataDescriptorInstructionFieldV1(name=name, param=param, visibility=visibility, constraints=constraints)
        ]
    elif isinstance(field, ResolvedFieldGroup):
        # TODO the protocol defines a PARAM_GROUP struct (with ITERATION_TYPE) for nested fields; for now nested
        #      fields are flattened, matching the existing v1 contract behavior. Revisit once PARAM_GROUP device
        #      semantics (notably BUNDLED iteration) are finalized in the Ethereum app specifications.
        instructions: list[CalldataDescriptorInstructionFieldV1] = []
        for nested_field in field.fields:
            if (
                nested_instructions := _convert_v2_field(
                    convert_path=convert_path, field=nested_field, enums=enums, maps=maps, out=out
                )
            ) is None:
                return None
            instructions.extend(nested_instructions)
        return instructions
    else:
        return out.error(
            title="Unknown field type",
            message=f"Unexpected field type: {type(field)}",
        )


def _normalize_eip712_constraints(
    constraints: list[str], type_family: CalldataDescriptorTypeFamily, type_size: int | None, out: OutputAdder
) -> list[str] | None:
    """
    Encode visibility constraints the way the device compares the leaf of a typed message: byte for byte, on the one
    encoding a value has (see "Leaf encoding" in doc/eip712.md of app-ethereum-dev).

    :param constraints: hex encoded constraints, encoded for the type family
    :param type_family: type family of the leaf
    :param type_size: size of the type of the leaf, in bytes
    :param out: error handler
    :return: hex encoded constraints, or None on error
    """
    normalized: list[str] = []
    for constraint in constraints:
        payload = from_hex(constraint)
        match type_family:
            case CalldataDescriptorTypeFamily.UINT | CalldataDescriptorTypeFamily.INT:
                # no leading zero byte, unless the value is zero; only a negative integer has the size of its type
                negative = (
                    type_family is CalldataDescriptorTypeFamily.INT and len(payload) == type_size and payload[0] >= 0x80
                )
                if not negative:
                    payload = payload.lstrip(b"\x00") or b"\x00"
            case CalldataDescriptorTypeFamily.ADDRESS:
                if len(payload) > ADDRESS_LENGTH:
                    return out.error(
                        title="Invalid visibility condition value",
                        message=f"An address constraint is {ADDRESS_LENGTH} bytes, {constraint} is {len(payload)}.",
                    )
                payload = payload.rjust(ADDRESS_LENGTH, b"\x00")
            case CalldataDescriptorTypeFamily.BYTES if type_size is not None and len(payload) != type_size:
                return out.error(
                    title="Invalid visibility condition value",
                    message=f"A bytes{type_size} constraint is exactly {type_size} bytes, {constraint} is "
                    f"{len(payload)}.",
                )
        normalized.append(f"0x{payload.hex()}")
    return normalized


def _constrained_value_width(value: CalldataDescriptorValueV1) -> int | None:
    """
    Byte length the device will compare a constraint against, when it can be determined statically.

    A static ABI leaf is read as a whole calldata chunk, so a ``bytesN`` value carries its ABI zero
    padding and a constraint has to carry it too. Dynamic leaves, slices and constants only get their
    length at signing time, so their width is left to the descriptor author.

    :param value: the value the field formatter reads
    :return: width in bytes, or None if it is not known at conversion time
    """
    if not isinstance(value, CalldataDescriptorValuePathV1):
        return None
    if not isinstance(value.binary_path, CalldataDescriptorDataPathV1):
        return None
    match value.binary_path.elements[-1]:
        case CalldataDescriptorPathElementLeafV1(leaf_type=CalldataDescriptorPathLeafType.STATIC_LEAF):
            return CALLDATA_CHUNK_SIZE
        case _:
            return None


def _convert_v2_constraints(
    values: list[ScalarType | None],
    type_family: CalldataDescriptorTypeFamily,
    type_size: int | None,
    value_width: int | None,
    out: OutputAdder,
) -> list[str] | None:
    """
    Convert visibility condition values to CONSTRAINT tag payloads (raw bytes, hex encoded).

    The device compares a constraint against the field value according to the type family of the
    value, so a constraint is encoded for that type rather than for the JSON type it was written
    with. Encoding it any other way builds a constraint that can never match, which silently turns
    a ``mustMatch`` guard off and a ``ifNotIn`` rule into an unconditional display.

    :param values: condition values from the descriptor
    :param type_family: type family of the value the field formatter reads
    :param type_size: declared width of that type, in bytes
    :param value_width: width the device will compare on, when known (see _constrained_value_width)
    :param out: error handler
    :return: hex encoded constraint payloads, or None on error
    """
    if not values:
        return out.error(
            title="Empty visibility condition",
            message="Visibility conditions must define at least one value.",
        )
    if len(values) > MAX_FIELD_CONSTRAINTS:
        return out.error(
            title="Too many visibility condition values",
            message=f"At most {MAX_FIELD_CONSTRAINTS} values are supported per field, got {len(values)}.",
        )

    constraints: list[str] = []
    for value in values:
        if (
            payload := _encode_v2_constraint(
                value=value,
                type_family=type_family,
                type_size=type_size,
                value_width=value_width,
                out=out,
            )
        ) is None:
            return None

        if not 1 <= len(payload) <= 255:
            return out.error(
                title="Invalid visibility condition value",
                message=f"Constraint value must encode to 1 to 255 bytes, {value} encodes to {len(payload)}.",
            )
        constraints.append(f"0x{payload.hex()}")

    return constraints


def _fits_unsigned(value: int, type_size: int | None) -> bool:
    """Whether an unsigned value can be held by a field of the given width (an unknown width fits)."""
    return type_size is None or value.bit_length() <= type_size * 8


def _fits_signed(value: int, type_size: int) -> bool:
    """Whether a signed value can be held by a field of the given width."""
    bound = 1 << (type_size * 8 - 1)
    return -bound <= value < bound


def _encode_v2_constraint(
    value: ScalarType | None,
    type_family: CalldataDescriptorTypeFamily,
    type_size: int | None,
    value_width: int | None,
    out: OutputAdder,
) -> bytes | None:
    """
    Encode a single condition value for the way the device compares the given type family.

    :param value: condition value from the descriptor
    :param type_family: type family of the value the field formatter reads
    :param type_size: declared width of that type, in bytes
    :param value_width: width the device will compare on, when known
    :param out: error handler
    :return: raw constraint payload, or None on error
    """

    def unsupported(reason: str) -> bytes | None:
        out.error(
            title="Unsupported visibility condition value",
            message=f"Value {value!r} cannot constrain a {type_family.name.lower()} field: {reason}.",
        )
        return None

    # A string field carries its text in calldata, so a "0x" prefixed value is that text and never a
    # hex payload — parsing it as one would reject a perfectly valid string constraint.
    hex_payload: bytes | None = None
    if isinstance(value, str) and value.startswith("0x") and type_family is not CalldataDescriptorTypeFamily.STRING:
        try:
            hex_payload = from_hex(value)
        except ValueError:
            return out.error(
                title="Invalid visibility condition value",
                message=f"Value {value} is not valid hexadecimal.",
            )

    match type_family:
        # compared numerically on 256 bits, so any width encodes the same value, but a value the
        # field is too narrow to ever hold can never match
        case CalldataDescriptorTypeFamily.UINT:
            if hex_payload is not None:
                if not _fits_unsigned(int.from_bytes(hex_payload, byteorder="big"), type_size):
                    return unsupported(f"it does not fit in the {type_size} bytes of the field")
                return hex_payload
            if isinstance(value, bool):
                return bytes([1 if value else 0])
            if isinstance(value, int):
                if value < 0:
                    return unsupported("an unsigned field cannot match a negative value")
                if not _fits_unsigned(value, type_size):
                    return unsupported(f"it does not fit in the {type_size} bytes of the field")
                return value.to_bytes(max(1, (value.bit_length() + 7) // 8), byteorder="big")
            return unsupported("expected an integer or a hexadecimal string")

        # compared as decimal strings, and the device only reads a constraint as signed when it is
        # exactly as wide as the type, so a negative value has to carry its sign extension, and a
        # positive one the type cannot hold would be read back with the opposite sign
        case CalldataDescriptorTypeFamily.INT:
            if hex_payload is not None:
                # a constraint wider than the type fails to format on the device, and is skipped
                if type_size is not None and len(hex_payload) > type_size:
                    return unsupported(f"it is wider than the {type_size} bytes of the field")
                return hex_payload
            if isinstance(value, bool) or not isinstance(value, int):
                return unsupported("expected an integer or a hexadecimal string")
            if type_size is None:
                return unsupported("the width of the field is unknown, so the value cannot be encoded")
            if not _fits_signed(value, type_size):
                return unsupported(f"it does not fit in the {type_size} bytes of the field")
            if value >= 0:
                return value.to_bytes(max(1, (value.bit_length() + 7) // 8), byteorder="big")
            return value.to_bytes(type_size, byteorder="big", signed=True)

        # right aligned on 20 bytes before comparison, so any width up to 20 encodes the same address
        case CalldataDescriptorTypeFamily.ADDRESS:
            if hex_payload is None:
                return unsupported("expected a hexadecimal string")
            if len(hex_payload) > ADDRESS_LENGTH:
                return unsupported(f"an address constraint is at most {ADDRESS_LENGTH} bytes")
            return hex_payload

        # any non zero byte reads as true, so a single byte is enough
        case CalldataDescriptorTypeFamily.BOOL:
            if isinstance(value, bool):
                return bytes([1 if value else 0])
            if isinstance(value, int) and value in (0, 1):
                return bytes([value])
            return unsupported("expected a boolean")

        # compared byte for byte against the whole value, so the constraint has to be exactly as wide
        case CalldataDescriptorTypeFamily.BYTES:
            if hex_payload is None:
                return unsupported("expected a hexadecimal string, the device compares bytes byte for byte")
            if type_size is not None and len(hex_payload) > type_size:
                return unsupported(f"it is wider than the {type_size} bytes of the field")
            if value_width is None:
                return hex_payload
            if len(hex_payload) > value_width:
                return unsupported(f"it is wider than the {value_width} bytes the device compares")
            # a static bytesN is left aligned in its calldata chunk and compared on the whole chunk
            return hex_payload.ljust(value_width, b"\x00")

        # compared byte for byte against the whole value: a "0x" prefixed value is the text itself,
        # not a hex payload, because that is what a string field carries in calldata
        case CalldataDescriptorTypeFamily.STRING:
            if not isinstance(value, str):
                return unsupported("expected a string")
            return value.encode("utf-8")

        case CalldataDescriptorTypeFamily.UFIXED | CalldataDescriptorTypeFamily.FIXED:
            return unsupported("fixed precision numbers are not supported")

        case _:
            return unsupported("unsupported type family")


def _convert_v2_value(
    path_str: str | None,
    value: ScalarType | None,
    format_type: FieldFormat | None,
    convert_path: DataPathConverter,
    out: OutputAdder,
) -> CalldataDescriptorValueV1 | None:
    """
    Convert a v2 resolved path/value to a calldata protocol value.

    In v2, the resolved model stores path as a string and value as a scalar.
    We parse the string path back into DataPath/ContainerPath objects and reuse the v1 binary encoding.

    :param path_str: v2 resolved path string (e.g. "#.amount", "@.from")
    :param value: v2 resolved constant value
    :param format_type: field format type
    :param convert_path: strategy converting a resolved data path to a calldata value
    :param out: error handler
    :return: calldata protocol value or None on error
    """
    if path_str is not None:
        try:
            parsed_path = to_path(str(path_str))
        except (ValueError, Exception) as e:
            return out.error(
                title="Invalid path",
                message=f'Failed to parse path "{path_str}": {e}',
            )

        if isinstance(parsed_path, ContainerPath):
            return convert_container_path(parsed_path, out)
        elif isinstance(parsed_path, DataPath):
            return convert_path(parsed_path, out)
        else:
            return out.error(
                title="Unsupported path type",
                message=f'Descriptor paths are not supported in calldata conversion: "{path_str}"',
            )

    elif value is not None:
        # Reconstruct a v1-compatible constant value
        abi_type = _format_to_abi_type(format_type)
        raw = encode_value(value, abi_type, out)
        if raw is None:
            return None
        return CalldataDescriptorValueConstantV1(
            type_family=CalldataDescriptorTypeFamily[abi_type.name],
            type_size=len(raw) // 2 - 1,
            value=value,
            raw=raw,
        )

    return out.error(
        title="Invalid field",
        message="Field must have either a path or a value.",
    )


def _format_to_abi_type(format_type: FieldFormat | None) -> ABIDataType:
    """Map a field format to the expected ABI data type (for constant value encoding)."""
    match format_type:
        case None | FieldFormat.RAW | FieldFormat.ORACLE:
            return ABIDataType.STRING
        case (
            FieldFormat.AMOUNT
            | FieldFormat.TOKEN_AMOUNT
            | FieldFormat.DURATION
            | FieldFormat.DATE
            | FieldFormat.UNIT
            | FieldFormat.NFT_NAME
            | FieldFormat.ENUM
        ):
            return ABIDataType.UINT
        case FieldFormat.ADDRESS_NAME | FieldFormat.INTEROPERABLE_ADDRESS_NAME:
            return ABIDataType.ADDRESS
        case FieldFormat.CALL_DATA:
            return ABIDataType.BYTES
        case FieldFormat.TOKEN_TICKER:
            return ABIDataType.ADDRESS
        case FieldFormat.CHAIN_ID:
            return ABIDataType.UINT
        case _:
            return ABIDataType.STRING


def _convert_v2_param(
    convert_path: DataPathConverter,
    field: ResolvedFieldDescription,
    enums: dict[str, int],
    maps: MapEntries,
    out: OutputAdder,
) -> CalldataDescriptorParamV1 | None:
    """
    Convert v2 resolved field parameters to a calldata descriptor field parameter.

    This mirrors the v1 convert_param logic but works with v2 resolved types.

    :param convert_path: strategy converting a resolved data path to a calldata value (ABI or EIP-712 navigation)
    :param field: v2 resolved field description
    :param enums: mapping of source descriptor enum ids to calldata descriptor enum ids
    :param maps: device side maps of the descriptor, map lookups the device has to do are registered in it
    :param out: error handler
    :return: calldata protocol field parameter or None on error
    """
    path_str = str(field.path) if field.path is not None else None
    if (value := _convert_v2_value(path_str, field.value, field.format, convert_path, out)) is None:
        return None

    def _deployment_map_key(value_map: ResolvedValueMap) -> str | None:
        # only for maps keyed on the chain id or the contract address, which the descriptor may not know
        key_path = value_map.keyPath
        by_chain_id = isinstance(key_path, ContainerPath) and key_path.field == ContainerField.CHAIN_ID
        if (key := maps.chain_id if by_chain_id else maps.address) is None:
            return out.error(
                title="Missing deployment",
                message=f"Map {value_map.map} is keyed by {key_path}, which the descriptor does not declare.",
            )
        return str(key)

    def _lookup_deployment_value(value_map: ResolvedValueMap, key: str) -> ResolvedValueConstant | None:
        if (map_value := lookup_map_value(value_map.values, key)) is None:
            return out.error(
                title="Missing map value",
                message=f"""Map {value_map.map} has no value for {value_map.keyPath} "{key}".""",
            )
        return map_value

    def _check_token_chain(params: object) -> bool:
        """
        Check that a token is on the transaction chain: PARAM_TOKEN_AMOUNT and PARAM_TOKEN have no chain id tag, the
        device looks the token up on the transaction chain, so a token on another chain would be displayed with a
        wrong ticker and decimals.

        :param params: token amount or token ticker parameters
        :return: True if the token is on the transaction chain, False on error (reported)
        """
        chain_id = getattr(params, "chainId", None)
        if isinstance(chain_id, ResolvedValueMap) and is_deployment_key(chain_id.keyPath):
            if (key := _deployment_map_key(chain_id)) is None:
                return False
            if (map_value := _lookup_deployment_value(chain_id, key)) is None:
                return False
            chain_id = map_value.value
        # a chain id read from the transaction is only safe if it is the transaction chain itself
        chain_id_path = getattr(params, "chainIdPath", None)
        other_chain_path = chain_id_path is not None and not (
            isinstance(chain_id_path, ContainerPath) and chain_id_path.field == ContainerField.CHAIN_ID
        )
        if (chain_id is not None and (maps.chain_id is None or chain_id != maps.chain_id)) or other_chain_path:
            out.error(
                title="Unsupported token chain",
                message=f"""Token "{field.label}" may be on another chain than the transaction, which cannot be """
                "encoded: the device looks the token up on the transaction chain.",
            )
            return False
        return True

    def _convert_resolved_value(
        resolved_value: ResolvedValuePath | ResolvedValueConstant | ResolvedValueMap | None,
        abi_type: ABIDataType,
    ) -> CalldataDescriptorValueV1 | None:
        if resolved_value is None:
            return None
        if isinstance(resolved_value, ResolvedValueMap):
            # the calldata descriptor is generated for a single deployment, so a map keyed on the chain id or target
            # contract address resolves to a constant, other keys are only known when the transaction is signed and
            # the device looks the value up in the map entries provided with the descriptor
            if not is_deployment_key(resolved_value.keyPath):
                return maps.map_ref(resolved_value, abi_type, convert_path, out)
            if (key := _deployment_map_key(resolved_value)) is None:
                return None
            if (map_value := _lookup_deployment_value(resolved_value, key)) is None:
                return None
            resolved_value = map_value
        if isinstance(resolved_value, ResolvedValuePath):
            return _convert_v2_value(str(resolved_value.path), None, None, convert_path, out)
        if isinstance(resolved_value, ResolvedValueConstant):
            raw = encode_value(resolved_value.value, abi_type, out)
            if raw is None:
                return None
            return CalldataDescriptorValueConstantV1(
                type_family=CalldataDescriptorTypeFamily[abi_type.name],
                type_size=len(raw) // 2 - 1,
                value=resolved_value.value,
                raw=raw,
            )
        return None

    match field.format:
        case None | FieldFormat.RAW:
            return CalldataDescriptorParamRawV1(value=value)

        case FieldFormat.ADDRESS_NAME:
            types: list[TrustedNameType] = []
            sources: list[TrustedNameSource] = []
            sender_addresses: list[Address] | None = None

            if field.params is not None:
                address_params = field.params
                if (input_types := getattr(address_params, "types", None)) is not None:
                    for input_type in input_types:
                        if input_type == AddressNameType.CONTRACT:
                            types.append(TrustedNameType.SMART_CONTRACT)
                        else:
                            types.append(TrustedNameType(input_type))

                for type_ in types:
                    match type_:
                        case TrustedNameType.EOA | TrustedNameType.WALLET | TrustedNameType.COLLECTION:
                            sources.append(TrustedNameSource.ENS)
                            sources.append(TrustedNameSource.UNSTOPPABLE_DOMAIN)
                            sources.append(TrustedNameSource.FREENAME)
                        case TrustedNameType.SMART_CONTRACT | TrustedNameType.TOKEN:
                            sources.append(TrustedNameSource.CRYPTO_ASSET_LIST)
                        case TrustedNameType.CONTEXT_ADDRESS:
                            sources.append(TrustedNameSource.DYNAMIC_RESOLVER)
                        case _:
                            pass

                if (input_sources := getattr(address_params, "sources", None)) is not None:
                    for input_source in input_sources:
                        if input_source.lower() == "local":
                            sources.append(TrustedNameSource.LOCAL_ADDRESS_BOOK)
                            sources.append(TrustedNameSource.MULTISIG_ADDRESS_BOOK)
                        if input_source.lower() in set(TrustedNameSource):
                            sources.append(TrustedNameSource(input_source.lower()))

                input_sender_addresses = getattr(address_params, "senderAddress", None)
                if isinstance(input_sender_addresses, ResolvedValueMap):
                    # sender addresses are constants in the TRUSTED_NAME struct, the device cannot look them up
                    if not is_deployment_key(input_sender_addresses.keyPath):
                        return out.error(
                            title="Unsupported map key",
                            message=f"Sender addresses cannot be looked up in map {input_sender_addresses.map} using "
                            f"key {input_sender_addresses.keyPath}: the device only accepts constant sender "
                            "addresses, so only @.chainId and @.to keys are supported.",
                        )
                    if (key := _deployment_map_key(input_sender_addresses)) is None:
                        return None
                    if (sender_address := _lookup_deployment_value(input_sender_addresses, key)) is None:
                        return None
                    sender_addresses = [Address(str(sender_address.value))]
                elif isinstance(input_sender_addresses, str):
                    sender_addresses = [Address(input_sender_addresses)]
                else:
                    sender_addresses = input_sender_addresses

            types = list(TrustedNameType) if not types else list(dict.fromkeys(types))
            sources = list(TrustedNameSource) if not sources else list(dict.fromkeys(sources))

            return CalldataDescriptorParamTrustedNameV1(
                value=value, types=types, sources=sources, sender_addresses=sender_addresses
            )

        case FieldFormat.ENUM:
            if field.params is None:
                return out.error(
                    title="Missing enum parameters",
                    message="Enum format requires parameters.",
                )
            # V2 enum params have ref (e.g., "$.metadata.enums.myEnum")
            # Extract the enum ID from the ref path
            ref = getattr(field.params, "ref", None)
            if ref is None:
                return out.error(
                    title="Missing enum reference",
                    message="Enum parameters must include a $ref.",
                )
            enum_id_str = str(ref).split(".")[-1]
            if (enum_id := enums.get(enum_id_str)) is None:
                return out.error(
                    title="Invalid enum id",
                    message=f"Failed finding descriptor id for enum {enum_id_str}, please report this bug",
                )
            return CalldataDescriptorParamEnumV1(value=value, id=enum_id)

        case FieldFormat.ORACLE:
            # the device shows the string the Trust Service resolved for the field value, looked up in its MAP_ENTRY
            if not isinstance(field.params, ResolvedOracleParameters):
                return out.error(
                    title="Missing oracle parameters",
                    message=f"""Field "{field.label}" has the oracle format, which requires an oracle reference.""",
                )
            if not isinstance(field.path, DataPath | ContainerPath):
                return out.error(
                    title="Unsupported oracle field",
                    message=f"""Field "{field.label}" is resolved by an oracle, its value must be read from the """
                    "operation.",
                )
            if (oracle_value := maps.oracle_ref(field.path, field.params, convert_path, out)) is None:
                return None
            return CalldataDescriptorParamRawV1(value=oracle_value)

        case FieldFormat.UNIT:
            if field.params is None:
                return out.error(
                    title="Missing unit parameters",
                    message="Unit format requires parameters.",
                )
            return CalldataDescriptorParamUnitV1(
                value=value,
                base=getattr(field.params, "base", ""),
                decimals=getattr(field.params, "decimals", None),
                prefix=getattr(field.params, "prefix", None),
            )

        case FieldFormat.DURATION:
            return CalldataDescriptorParamDurationV1(value=value)

        case FieldFormat.NFT_NAME:
            if field.params is None:
                return out.error(
                    title="Missing NFT parameters",
                    message="NFT name format requires parameters.",
                )
            if not isinstance(field.params, ResolvedNftNameParameters):
                return out.error(
                    title="Missing collection",
                    message="NFT name parameters must include a resolved collection value.",
                )
            if (collection_value := _convert_resolved_value(field.params.collection, ABIDataType.ADDRESS)) is None:
                return None
            return CalldataDescriptorParamNFTV1(value=value, collection=collection_value)

        case FieldFormat.CALL_DATA:
            if field.params is None:
                return out.error(
                    title="Missing calldata parameters",
                    message="Calldata format requires parameters.",
                )
            if not isinstance(field.params, ResolvedCallDataParameters):
                return out.error(
                    title="Missing callee",
                    message="Calldata parameters must include a resolved callee value.",
                )

            if (callee := _convert_resolved_value(field.params.callee, ABIDataType.ADDRESS)) is None:
                return None

            selector_val = _convert_resolved_value(field.params.selector, ABIDataType.STRING)
            amount_val = _convert_resolved_value(field.params.amount, ABIDataType.UINT)
            spender_val = _convert_resolved_value(field.params.spender, ABIDataType.ADDRESS)
            chain_id_val = _convert_resolved_value(field.params.chainId, ABIDataType.UINT)

            # an optional parameter that is set but fails to convert must reject the field, not be omitted
            if (
                (field.params.selector is not None and selector_val is None)
                or (field.params.amount is not None and amount_val is None)
                or (field.params.spender is not None and spender_val is None)
                or (field.params.chainId is not None and chain_id_val is None)
            ):
                return None

            return CalldataDescriptorParamCalldataV1(
                value=value,
                callee=callee,
                selector=selector_val,
                chain_id=chain_id_val,
                amount=amount_val,
                spender=spender_val,
            )

        case FieldFormat.DATE:
            if field.params is None:
                return out.error(
                    title="Missing date parameters",
                    message="Date format requires parameters.",
                )
            encoding = getattr(field.params, "encoding", None)
            if encoding == DateEncoding.TIMESTAMP:
                date_type = CalldataDescriptorDateType.UNIX
            elif encoding == DateEncoding.BLOCKHEIGHT:
                date_type = CalldataDescriptorDateType.BLOCK_HEIGHT
            else:
                return out.error(
                    title="Unsupported date encoding",
                    message=f"Date encoding '{encoding}' is not supported.",
                )
            return CalldataDescriptorParamDatetimeV1(value=value, date_type=date_type)

        case FieldFormat.AMOUNT:
            return CalldataDescriptorParamAmountV1(value=value)

        case FieldFormat.TOKEN_TICKER:
            # tokenTicker maps to PARAM_TOKEN: the field value is the token address, ticker is resolved by the device.
            if field.params is not None and not _check_token_chain(field.params):
                return None
            # native_currencies is left unset: PARAM_TOKEN supports NATIVE_CURRENCY, but tokenTicker has no such param.
            return CalldataDescriptorParamTokenV1(value=value)

        case FieldFormat.CHAIN_ID:
            # chainId maps to PARAM_NETWORK: the field value is the chain ID, network name is resolved by the device.
            return CalldataDescriptorParamNetworkV1(value=value)

        case FieldFormat.TOKEN_AMOUNT:
            token_path: CalldataDescriptorValueV1 | None = None
            native_currencies: list[Address] | None = None
            threshold: HexStr | None = None
            above_threshold_message: str | None = None

            if field.params is not None:
                token = getattr(field.params, "token", None)
                if (token_path := _convert_resolved_value(token, ABIDataType.ADDRESS)) is None and token is not None:
                    return None

                if not _check_token_chain(field.params):
                    return None

                threshold = getattr(field.params, "threshold", None)
                native_currencies = getattr(field.params, "nativeCurrencyAddress", None)
                above_threshold_message = getattr(field.params, "message", None)

            return CalldataDescriptorParamTokenAmountV1(
                value=value,
                token=token_path,
                native_currencies=native_currencies,
                threshold=threshold,
                above_threshold_message=above_threshold_message,
            )

        case _:
            return out.error(
                title="Unsupported format",
                message=f"Field format '{field.format}' is not supported for calldata conversion.",
            )


# --- EIP-712 message conversion ("EIP712 v2" in the Ethereum app specifications) ---


def _convert_eip712_descriptors(
    input_descriptor: InputERC7730Descriptor,
    source: HttpUrl | None,
    chain_id: int | None,
    out: OutputAdder,
) -> list[CalldataDescriptor]:
    """
    Generate calldata descriptors for a v2 input ERC-7730 descriptor with EIP-712 context.

    Unlike the contract binding (which navigates serialized calldata via the ABI), the EIP-712 binding reconstructs
    the message schema from the ``display.formats`` encodeType keys and navigates the message value tree.

    :param input_descriptor: deserialized v2 input ERC-7730 descriptor with EIP-712 context
    :param source: source of the descriptor file
    :param chain_id: if set, only emit descriptors for the given chain id
    :param out: error handler
    :return: output calldata descriptors (1 per chain + message primary type)
    """
    context = input_descriptor.context
    if not isinstance(context, InputEIP712Context):
        return []

    if chain_id is not None and context.eip712.deployments:
        deployment_chain_ids = {d.chainId for d in context.eip712.deployments}
        if chain_id not in deployment_chain_ids:
            return []

    if (resolved_descriptor := ERC7730InputToResolved().convert(input_descriptor, out)) is None:
        return []

    resolved_context = cast(ResolvedEIP712Context, resolved_descriptor.context)
    domain = resolved_context.eip712.domain
    has_deployments = len(resolved_context.eip712.deployments) > 0

    output_descriptors: list[CalldataDescriptor] = []

    # a descriptor without deployment is addressed by its domain separator only: its domain is the one of the descriptor
    deployments: list[ResolvedDeployment | None] = [*resolved_context.eip712.deployments] or [None]

    for deployment in deployments:
        # a deployment of another chain is not converted, so its conflicts with the domain are not reported either
        if chain_id is not None and deployment is not None and deployment.chainId != chain_id:
            continue

        if (binding := bind_domain(domain, deployment, out)) is None:
            continue

        if chain_id is not None and binding.chain_id is not None and chain_id != binding.chain_id:
            continue

        # the domain separator and the primary type hash address the message, an unknown network does not prevent that
        for encode_type_key, format in resolved_descriptor.display.formats.items():
            schema = reconstruct_schema(str(encode_type_key), domain, has_deployments, out)
            if schema is None:
                continue

            descriptor = _convert_eip712_message(
                descriptor=resolved_descriptor,
                binding=binding,
                domain=domain,
                domain_separator=resolved_context.eip712.domainSeparator,
                schema=schema,
                format=format,
                source=source,
                out=out,
            )

            if descriptor is not None:
                output_descriptors.append(descriptor)

    return output_descriptors


def _convert_eip712_message(
    descriptor: ResolvedERC7730Descriptor,
    binding: EIP712DomainBinding,
    domain: ResolvedDomain | None,
    domain_separator: str | None,
    schema: ReconstructedSchema,
    format: ResolvedFormat,
    source: HttpUrl | None,
    out: OutputAdder,
) -> CalldataDescriptor | None:
    """
    Generate a calldata descriptor for a single EIP-712 message primary type.

    :param descriptor: resolved v2 source ERC-7730 descriptor
    :param binding: chain id / verifying contract address of the domain for which the descriptor is generated
    :param domain: EIP-712 domain of the messages
    :param domain_separator: domain separator given by the descriptor, computed from the domain when not set
    :param schema: reconstructed EIP-712 schema (structs + primary type hash)
    :param format: v2 resolved format for the message
    :param source: source of the descriptor file
    :param out: error handler
    :return: output calldata descriptor or None if invalid
    """

    def convert_path(data_path: DataPath, out: OutputAdder) -> CalldataDescriptorValuePathV1 | None:
        return convert_eip712_data_path(data_path, schema.primary_type, schema.types, out)

    creator_legal_name: str | None = None
    creator_url: str | None = None
    deploy_date: str | None = None
    if descriptor.metadata.info is not None:
        # the v2 schema has no legal name: the owner is the one of the entity
        creator_legal_name = descriptor.metadata.info.legalName or descriptor.metadata.owner
        creator_url = str(descriptor.metadata.info.url) if descriptor.metadata.info.url else None
        deploy_date = (
            descriptor.metadata.info.deploymentDate.strftime("%Y-%m-%dT%H:%M:%SZ")
            if descriptor.metadata.info.deploymentDate
            else None
        )

    domain_fields = schema.types["EIP712Domain"]
    computed = compute_domain_separator(domain_fields, domain, binding, ListOutputAdder() if domain_separator else out)

    # a separator given by the descriptor has to be the one of the domain the descriptor declares: the device is given
    # the type of this domain, so a separator of another domain (for instance one with more members than the
    # descriptor declares) could never match a message
    if domain_separator:
        try:
            separator_bytes = from_hex(domain_separator)
        except ValueError:
            separator_bytes = b""
        if len(separator_bytes) != DOMAIN_SEPARATOR_LENGTH:
            return out.error(
                title="Invalid domain separator",
                message=f"Domain separator {domain_separator} must be a {DOMAIN_SEPARATOR_LENGTH} bytes hexadecimal "
                "string.",
            )
        domain_separator_hex = HexStr("0x" + separator_bytes.hex())
        if computed is None or from_hex(computed) != separator_bytes:
            return out.error(
                title="Domain separator mismatch",
                message=f"Domain separator {domain_separator} is not the one of the domain of the descriptor "
                f"({computed or 'it cannot be computed'}). Declare every member of the domain (name, version, "
                "chainId, verifyingContract, salt) so that its type can be reconstructed.",
            )
    elif computed is None:
        return None
    elif not domain_fields:
        return out.error(
            title="Missing domain",
            message="The domain separator cannot be computed: set the domain or the domain separator.",
        )
    else:
        domain_separator_hex = computed

    chain_id = binding.chain_id
    address = binding.address

    # enums and maps are provided to the device keyed by the message they are for
    enums = convert_enums(
        chain_id,
        address,
        descriptor.metadata.enums,
        domain_separator=domain_separator_hex,
        primary_type_hash=schema.primary_type_hash,
    )
    enums_by_id = {enum.enum_id: enum.id for enum in enums}
    maps = MapEntries(
        chain_id, address, domain_separator=domain_separator_hex, primary_type_hash=schema.primary_type_hash
    )

    fields: list[CalldataDescriptorInstructionFieldV1] = []
    for input_field in format.fields:
        if (
            output_fields := _convert_v2_field(
                convert_path=convert_path, field=input_field, enums=enums_by_id, maps=maps, out=out
            )
        ) is None:
            return None
        fields.extend(output_fields)

    # the device refuses a descriptor reading the value of the container, which a typed message does not have, and one
    # needing a chain or a contract the domain does not give
    containers = _container_values(fields)
    if CalldataDescriptorContainerPathValueV1.VALUE in containers:
        return out.error(
            title="Unsupported container path",
            message="@.value cannot be used in an EIP-712 message, the device refuses it.",
        )
    if CalldataDescriptorContainerPathValueV1.CHAIN_ID in containers and chain_id is None:
        return out.error(
            title="Missing chain id",
            message="@.chainId is read, but the domain has no chain id: declare a deployment or set it in the domain.",
        )
    if CalldataDescriptorContainerPathValueV1.TO in containers and address is None:
        return out.error(
            title="Missing contract",
            message="@.to is read, but the domain has no verifying contract: declare a deployment or set it in the "
            "domain.",
        )
    if chain_id is None and (formats := _chain_dependent_formats(format.fields)):
        return out.error(
            title="Missing chain id",
            message=f"The {', '.join(sorted(formats))} format needs the chain of the message, but the domain has no "
            "chain id: declare a deployment or set it in the domain.",
        )

    hash = hashlib.sha3_256()
    for field in fields:
        hash.update(from_hex(field.descriptor))

    schema_info = CalldataDescriptorInstructionEIP712SchemaV1(structs=schema.structs)

    message_info = CalldataDescriptorInstructionEIP712MessageInfoV1(
        chain_id=chain_id,
        address=address,
        domain_separator=domain_separator_hex,
        primary_type_hash=schema.primary_type_hash,
        hash=hash.digest().hex(),
        operation_type=first_not_none(format.intent, format.id, schema.primary_type),  # type: ignore[arg-type]
        creator_name=descriptor.metadata.owner,
        creator_legal_name=creator_legal_name,
        creator_url=creator_url,
        contract_name=descriptor.metadata.contractName or descriptor.context.id,
        deploy_date=deploy_date,
    )

    return CalldataDescriptorEIP712V1(
        source=source,
        network=ledger_network_id(chain_id) if chain_id is not None else None,
        chain_id=chain_id,
        address=address,
        domain_separator=domain_separator_hex,
        primary_type_hash=schema.primary_type_hash,
        schema_info=schema_info,
        message_info=message_info,
        enums=enums,
        maps=maps.entries,
        oracles=maps.oracles,
        fields=fields,
    )


# formats the device resolves with the chain of the message
_CHAIN_DEPENDENT_FORMATS = (
    FieldFormat.AMOUNT,
    FieldFormat.TOKEN_AMOUNT,
    FieldFormat.TOKEN_TICKER,
    FieldFormat.NFT_NAME,
    FieldFormat.ADDRESS_NAME,
)


def _chain_dependent_formats(fields: list[ResolvedFieldDescription | ResolvedFieldGroup]) -> set[str]:
    """Formats of the fields (nested ones included) the device resolves with the chain of the message."""
    formats: set[str] = set()
    for field in fields:
        if isinstance(field, ResolvedFieldGroup):
            formats |= _chain_dependent_formats(field.fields)
        elif field.visible != "never" and field.format in _CHAIN_DEPENDENT_FORMATS:
            formats.add(str(field.format))
    return formats


def _container_values(model: Any) -> set[CalldataDescriptorContainerPathValueV1]:
    """What a serialized instruction reads of the container: the values of its CONTAINER paths."""
    match model:
        case CalldataDescriptorContainerPathV1(value=value):
            return {value}
        case BaseModel():
            return set().union(*(_container_values(getattr(model, name)) for name in type(model).model_fields))
        case list():
            return set().union(*(_container_values(item) for item in model))
        case _:
            return set()
