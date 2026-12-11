from pathlib import Path

import pytest

from erc7730.convert.ledger.eip712.convert_erc7730_v2_to_eip712 import ERC7730V2toEIP712Converter
from erc7730.model.input.v2.descriptor import InputERC7730Descriptor
from tests.cases import path_id
from tests.files import ERC7730_EIP712_DESCRIPTORS, ERC7730_EXPECTED_LEGACY_EIP712_FAILURES

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("input_file", ERC7730_EIP712_DESCRIPTORS, ids=path_id)
def test_erc7730_registry_files(request: pytest.FixtureRequest, input_file: Path) -> None:
    """
    Test converting ERC-7730 => Ledger legacy EIP-712.

    Note the test only applies to descriptors with a single contract and message, and only checks output files are
    compliant with the Ledger legacy EIP-712 json schema.
    """
    if path_id(input_file) in ERC7730_EXPECTED_LEGACY_EIP712_FAILURES:
        request.applymarker(pytest.mark.xfail(strict=True, reason="unsupported by the legacy EIP-712 converter"))

    input_descriptor = InputERC7730Descriptor.load(input_file)
    result = ERC7730V2toEIP712Converter().convert(input_descriptor)
    assert result is not None, f"Conversion failed for {input_file.name}"
