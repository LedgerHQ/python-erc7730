"""
Tests for the conversion of fields resolved by an oracle (Ledger extension) to device side map lookups.

An oracle field is a PARAM_RAW whose value is a MAP_REF looking up a MAP_ENTRY of the Trust Service (source
TRUST_SERVICE): its key is the field value, its value the string the Trust Service resolves when the operation is
signed. Expected encodings follow app-ethereum (doc/tlv_structs.md#map_entry, and the Polymarket tests of
tests/functional/test_eip712_v2_fields.py).
"""

import json
from typing import Any

import pytest
from eth_utils import keccak

from erc7730.common.output import ListOutputAdder
from erc7730.convert.calldata.convert_erc7730_v2_input_to_calldata import (
    erc7730_v2_descriptor_to_calldata_descriptors,
)
from erc7730.convert.calldata.v1.tlv import tlv_oracle_map_entry, tlv_value
from erc7730.convert.resolved.v2.convert_erc7730_input_to_resolved import ERC7730InputToResolved
from erc7730.model.calldata.descriptor import CalldataDescriptor
from erc7730.model.calldata.v1.descriptor import CalldataDescriptorEIP712V1, CalldataDescriptorV1
from erc7730.model.calldata.v1.param import CalldataDescriptorParamRawV1
from erc7730.model.calldata.v1.value import (
    CalldataDescriptorMapSourceV1,
    CalldataDescriptorTypeFamily,
    CalldataDescriptorValueMapRefV1,
)
from erc7730.model.input.v2.descriptor import InputERC7730Descriptor
from erc7730.model.resolved.v2.display import ResolvedFieldDescription, ResolvedOracleParameters
from erc7730.model.resolved.v2.metadata import OracleDefinition

POLYGON = 137
POLYMARKET_EXCHANGE = "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E"
TOKEN_ID = 71321045679252212594626385532706912750332728571942532289631379312455583992563

ORDER = (
    "Order(uint256 salt,address maker,address signer,address taker,uint256 tokenId,uint256 makerAmount,"
    "uint256 takerAmount,uint256 expiration,uint256 nonce,uint256 feeRateBps,uint8 side,uint8 signatureType)"
)
REDEEM_POSITION = (
    "RedeemPosition(string conditionId,string assetId,string dstTokenAddress,string dstTokenChainId,"
    "string dstWalletAddress,uint256 expiration)"
)

ORACLES = {
    "predictionsToken": {"type": "predictions", "provider": "polymarket", "query": "tokenId"},
    "predictionsCondition": {"type": "predictions", "provider": "polymarket", "query": "conditionId"},
    "predictionsAsset": {"type": "predictions", "provider": "polymarket", "query": "assetId"},
}


def oracle_field(path: str, label: str, oracle: str) -> dict[str, Any]:
    return {"path": path, "label": label, "format": "oracle", "params": {"$ref": f"$.metadata.oracles.{oracle}"}}


def descriptor_json(
    context: dict[str, Any], encode_type: str, fields: list[dict[str, Any]], maps: dict[str, Any] | None = None
) -> str:
    return json.dumps(
        {
            "$schema": "specs/erc7730-v2.schema.json",
            "context": {"$id": "test", **context},
            "metadata": {
                "owner": "Polymarket",
                "oracles": ORACLES,
                **({"maps": {name: {"values": values} for name, values in maps.items()}} if maps else {}),
            },
            "display": {"formats": {encode_type: {"intent": "Place order", "fields": fields}}},
        }
    )


def convert(
    context: dict[str, Any],
    encode_type: str,
    fields: list[dict[str, Any]],
    maps: dict[str, Any] | None = None,
    out: ListOutputAdder | None = None,
) -> list[CalldataDescriptor]:
    descriptor = InputERC7730Descriptor.model_validate_json(descriptor_json(context, encode_type, fields, maps))
    return erc7730_v2_descriptor_to_calldata_descriptors(descriptor, out=out or ListOutputAdder())


def convert_eip712(
    encode_type: str, fields: list[dict[str, Any]], domain: dict[str, Any], **kwargs: Any
) -> CalldataDescriptorEIP712V1:
    if "verifyingContract" in domain:
        eip712 = {"deployments": [{"chainId": POLYGON, "address": POLYMARKET_EXCHANGE}], "domain": domain}
    else:
        # a domain with no contract is bound by its separator
        eip712 = {"deployments": [], "domain": domain, "domainSeparator": domain_separator(domain)}
    context = {"eip712": eip712}
    (descriptor,) = convert(context, encode_type, fields, **kwargs)
    assert isinstance(descriptor, CalldataDescriptorEIP712V1)
    return descriptor


def domain_separator(domain: dict[str, Any]) -> str:
    """hashStruct(domain) of a domain with a name, a version and a chain id."""
    type_hash = keccak(text="EIP712Domain(string name,string version,uint256 chainId)")
    encoded = keccak(text=domain["name"]) + keccak(text=domain["version"]) + domain["chainId"].to_bytes(32, "big")
    return "0x" + keccak(type_hash + encoded).hex()


def order(fields: list[dict[str, Any]], **kwargs: Any) -> CalldataDescriptorEIP712V1:
    domain = {"name": "Polymarket CTF Exchange", "version": "1", "chainId": POLYGON}
    return convert_eip712(ORDER, fields, domain | {"verifyingContract": POLYMARKET_EXCHANGE}, **kwargs)


def redeem_position(fields: list[dict[str, Any]], **kwargs: Any) -> CalldataDescriptorEIP712V1:
    domain = {"name": "BoxPolymarketRedeemPosition", "version": "1", "chainId": POLYGON}
    return convert_eip712(REDEEM_POSITION, fields, domain, **kwargs)


def oracle_value(descriptor: CalldataDescriptor, index: int) -> CalldataDescriptorValueMapRefV1:
    param = descriptor.fields[index].param
    assert isinstance(param, CalldataDescriptorParamRawV1)
    value = param.value
    assert isinstance(value, CalldataDescriptorValueMapRefV1)
    return value


def test_oracle_parameters_are_resolved() -> None:
    context = {"eip712": {"deployments": [{"chainId": POLYGON, "address": POLYMARKET_EXCHANGE}]}}
    descriptor = InputERC7730Descriptor.model_validate_json(
        descriptor_json(context, ORDER, [oracle_field("tokenId", "Outcome", "predictionsToken")])
    )
    resolved = ERC7730InputToResolved().convert(descriptor, ListOutputAdder())
    assert resolved is not None
    assert resolved.metadata.oracles == {name: OracleDefinition(**oracle) for name, oracle in ORACLES.items()}
    (field,) = next(iter(resolved.display.formats.values())).fields
    assert isinstance(field, ResolvedFieldDescription)
    assert field.params == ResolvedOracleParameters.model_validate(
        {"$ref": "$.metadata.oracles.predictionsToken", "oracle": OracleDefinition(**ORACLES["predictionsToken"])}
    )


def test_oracle_field_looks_up_a_trust_service_entry() -> None:
    descriptor = order([oracle_field("tokenId", "Outcome", "predictionsToken")])

    # the device shows the string the Trust Service resolved, looked up by the token id read from the message
    value = oracle_value(descriptor, 0)
    assert (value.type_family, value.type_size) == (CalldataDescriptorTypeFamily.STRING, None)
    assert value.map_ref.id == 0
    assert value.map_ref.source == CalldataDescriptorMapSourceV1.TRUST_SERVICE
    assert (value.map_ref.key.type_family, value.map_ref.key.type_size) == (CalldataDescriptorTypeFamily.UINT, 32)

    # MAP_REF: VERSION 1, ID 0, KEY, SOURCE TRUST_SERVICE
    key = tlv_value(value.map_ref.key)
    map_ref = "000101" + "010100" + "02" + f"{len(key):02x}" + key.hex() + "030101"
    # VALUE: VERSION 1, STRING, MAP_REF
    string = f"{CalldataDescriptorTypeFamily.STRING.value:02x}"
    assert tlv_value(value).hex() == "000101" + "0101" + string + "06" + f"{len(map_ref) // 2:02x}" + map_ref
    assert tlv_value(value).hex() in descriptor.fields[0].descriptor

    # nothing for CAL to sign, the Trust Service gets what it needs to build the entry
    assert descriptor.maps == []
    (oracle,) = descriptor.oracles
    assert oracle.oracle == OracleDefinition(**ORACLES["predictionsToken"])
    assert (oracle.ref, oracle.id, oracle.key) == ("$.metadata.oracles.predictionsToken", 0, value.map_ref.key)
    assert (oracle.domain_separator, oracle.primary_type_hash) == (
        descriptor.domain_separator,
        descriptor.message_info.primary_type_hash,
    )
    # bound to the message by its domain separator and primary type hash, not by a selector
    assert oracle.selector is None


def test_oracle_map_entry_tlv() -> None:
    descriptor = order([oracle_field("tokenId", "Outcome", "predictionsToken")])
    (oracle,) = descriptor.oracles

    # the key of an integer leaf of a typed message is its shortest big-endian form, as the host sends it
    key = TOKEN_ID.to_bytes((TOKEN_ID.bit_length() + 7) // 8, "big")
    value = b"Xi Jinping out before 2027? Yes"
    assert tlv_oracle_map_entry(oracle, key, value, 0x01020304).hex() == (
        "000101"
        + "0720"
        + descriptor.domain_separator[2:]
        + "0820"
        + descriptor.message_info.primary_type_hash[2:]
        + "040100"
        + f"05{len(key):02x}"
        + key.hex()
        + f"06{len(value):02x}"
        + value.hex()
        + "090101"
        + "0a0401020304"
    )


@pytest.mark.parametrize("size", [0, 256])
def test_oracle_map_entry_value_out_of_device_bounds_is_rejected(size: int) -> None:
    (oracle,) = order([oracle_field("tokenId", "Outcome", "predictionsToken")]).oracles
    with pytest.raises(ValueError):
        tlv_oracle_map_entry(oracle, b"\x01", b"x" * size, 0)


def test_oracles_of_a_message_get_one_id_each() -> None:
    descriptor = redeem_position(
        [
            oracle_field("conditionId", "Market", "predictionsCondition"),
            oracle_field("assetId", "Outcome", "predictionsAsset"),
        ]
    )
    assert [oracle_value(descriptor, i).map_ref.id for i in (0, 1)] == [0, 1]
    assert [(o.id, o.oracle.query) for o in descriptor.oracles] == [(0, "conditionId"), (1, "assetId")]
    for i in (0, 1):
        key = oracle_value(descriptor, i).map_ref.key
        # identifiers carried as strings: the key is the string content
        assert (key.type_family, key.type_size) == (CalldataDescriptorTypeFamily.STRING, None)


def test_oracle_used_twice_shares_its_id() -> None:
    descriptor = order(
        [
            oracle_field("tokenId", "Outcome", "predictionsToken"),
            oracle_field("salt", "Other outcome", "predictionsToken"),
        ]
    )
    assert [oracle_value(descriptor, i).map_ref.id for i in (0, 1)] == [0, 0]
    # the values read at the two paths can differ: the Trust Service has to resolve both
    assert [(oracle.id, oracle.key) for oracle in descriptor.oracles] == [
        (0, oracle_value(descriptor, i).map_ref.key) for i in (0, 1)
    ]


def test_oracle_used_twice_on_the_same_path_is_listed_once() -> None:
    descriptor = order(
        [
            oracle_field("tokenId", "Outcome", "predictionsToken"),
            oracle_field("tokenId", "Same outcome", "predictionsToken"),
        ]
    )
    assert [oracle_value(descriptor, i).map_ref.id for i in (0, 1)] == [0, 0]
    (oracle,) = descriptor.oracles
    assert oracle.key == oracle_value(descriptor, 0).map_ref.key


def test_oracle_and_static_map_do_not_share_ids() -> None:
    fields = [
        {
            "path": "makerAmount",
            "label": "Amount",
            "format": "tokenAmount",
            "params": {"token": {"map": "$.metadata.maps.tokens", "keyPath": "side"}},
        },
        oracle_field("tokenId", "Outcome", "predictionsToken"),
    ]
    descriptor = order(fields, maps={"tokens": {"0": POLYMARKET_EXCHANGE}})
    (entry,) = descriptor.maps
    (oracle,) = descriptor.oracles
    assert (entry.id, entry.source) == (0, CalldataDescriptorMapSourceV1.CAL)
    assert oracle.id == oracle_value(descriptor, 1).map_ref.id == 1


def test_oracle_field_of_a_transaction() -> None:
    context = {"contract": {"deployments": [{"chainId": POLYGON, "address": POLYMARKET_EXCHANGE}]}}
    (descriptor,) = convert(
        context, "redeem(uint256 tokenId, uint256 amount)", [oracle_field("tokenId", "Outcome", "predictionsToken")]
    )
    assert isinstance(descriptor, CalldataDescriptorV1)
    value = oracle_value(descriptor, 0)
    assert value.map_ref.source == CalldataDescriptorMapSourceV1.TRUST_SERVICE
    (oracle,) = descriptor.oracles
    assert (oracle.chain_id, oracle.address, oracle.selector) == (POLYGON, POLYMARKET_EXCHANGE.lower(), "0x7cbc2373")
    assert (oracle.domain_separator, oracle.primary_type_hash) == (None, None)


@pytest.mark.parametrize(
    "field",
    [
        pytest.param(oracle_field("tokenId", "Outcome", "unknown"), id="unknown_oracle"),
        pytest.param(
            {"path": "tokenId", "label": "Outcome", "format": "oracle", "params": {"$ref": "$.metadata.enums.e"}},
            id="not_an_oracle",
        ),
        pytest.param({"path": "tokenId", "label": "Outcome", "format": "oracle"}, id="no_oracle"),
    ],
)
def test_invalid_oracle_fields_are_rejected(field: dict[str, Any]) -> None:
    out = ListOutputAdder()
    context = {"eip712": {"deployments": [{"chainId": POLYGON, "address": POLYMARKET_EXCHANGE}]}}
    assert convert(context, ORDER, [field], out=out) == []
    assert out.has_errors


def test_descriptor_with_oracles_round_trips() -> None:
    descriptor = order([oracle_field("tokenId", "Outcome", "predictionsToken")])
    payload = descriptor.model_dump_json()
    assert '"source":"TRUST_SERVICE"' in payload
    assert CalldataDescriptorEIP712V1.model_validate_json(payload) == descriptor
