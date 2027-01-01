import json

import pytest

from erc7730.convert.convert import convert_and_raise_errors
from erc7730.convert.resolved.convert_erc7730_input_to_resolved import ERC7730InputToResolved
from erc7730.convert.resolved.v2.convert_erc7730_input_to_resolved import (
    ERC7730InputToResolved as ERC7730V2InputToResolved,
)
from erc7730.model.input.descriptor import InputERC7730Descriptor
from erc7730.model.input.v2.descriptor import InputERC7730Descriptor as InputERC7730V2Descriptor

ADDRESS = "0x0000000000000000000000000000000000000001"
SIGNATURE = "approve(address spender,uint256 amount)"
ABI = [
    {
        "type": "function",
        "name": "approve",
        "inputs": [{"name": "spender", "type": "address"}, {"name": "amount", "type": "uint256"}],
        "outputs": [],
        "stateMutability": "nonpayable",
    }
]

THRESHOLDS = [
    (0, "0x00"),
    (255, "0xff"),
    (256, "0x0100"),
    (1000000, "0x0f4240"),
    (2**256 - 1, "0x" + "ff" * 32),
]


def descriptor(version: int, threshold: int) -> str:
    contract: dict[str, object] = {"deployments": [{"chainId": 1, "address": ADDRESS}]}
    if version == 1:
        contract["abi"] = ABI
    return json.dumps(
        {
            "context": {"$id": "test", "contract": contract},
            "metadata": {"owner": "Test"},
            "display": {
                "formats": {
                    SIGNATURE: {
                        "intent": "Approve",
                        "fields": [
                            {
                                "path": "amount",
                                "label": "Amount",
                                "format": "tokenAmount",
                                "params": {"token": ADDRESS, "threshold": threshold, "message": "Unlimited"},
                            }
                        ],
                    }
                }
            },
        }
    )


def resolved_threshold(resolved: object) -> str:
    dumped = json.loads(resolved.model_dump_json(by_alias=True))  # type: ignore[attr-defined]
    (display_format,) = dumped["display"]["formats"].values()
    return display_format["fields"][0]["params"]["threshold"]


@pytest.mark.parametrize("threshold, expected", THRESHOLDS)
def test_integer_threshold_v1(threshold: int, expected: str) -> None:
    input_descriptor = InputERC7730Descriptor.model_validate_json(descriptor(1, threshold))
    assert resolved_threshold(convert_and_raise_errors(input_descriptor, ERC7730InputToResolved())) == expected


@pytest.mark.parametrize("threshold, expected", THRESHOLDS)
def test_integer_threshold_v2(threshold: int, expected: str) -> None:
    input_descriptor = InputERC7730V2Descriptor.model_validate_json(descriptor(2, threshold))
    assert resolved_threshold(convert_and_raise_errors(input_descriptor, ERC7730V2InputToResolved())) == expected
