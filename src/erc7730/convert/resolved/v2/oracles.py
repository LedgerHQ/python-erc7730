from erc7730.common.output import OutputAdder
from erc7730.model.paths import DescriptorPath, Field
from erc7730.model.paths.path_ops import descriptor_path_strip_prefix

ORACLES_PATH = DescriptorPath(elements=[Field(identifier="metadata"), Field(identifier="oracles")])


def get_oracle_id(path: DescriptorPath, out: OutputAdder) -> str | None:
    """
    Get the id of the oracle a descriptor path references (Ledger extension).

    :param path: reference to an oracle, such as ``$.metadata.oracles.predictionsToken``
    :param out: error handler
    :return: oracle id, or None if the path does not directly reference an entry of ``metadata.oracles``
    """
    try:
        tail = descriptor_path_strip_prefix(path, ORACLES_PATH)
    except ValueError:
        return out.error(
            title="Invalid oracle reference path",
            message=f"Oracles must be defined at {ORACLES_PATH}, {path} is not a valid oracle reference.",
        )
    if len(tail.elements) != 1 or not isinstance(element := tail.elements[0], Field):
        return out.error(
            title="Invalid oracle reference path",
            message=f"Oracles must be defined directly under {ORACLES_PATH}, {path} is not a valid oracle reference.",
        )
    return element.identifier
