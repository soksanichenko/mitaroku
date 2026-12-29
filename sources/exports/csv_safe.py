"""Protection of CSV cells against spreadsheet formula injection."""

# A cell that starts with one of these may be run as a formula by a spreadsheet.
FORMULA_STARTS = ('=', '+', '-', '@', '\t', '\r')


def escape(cell: str) -> str:
    """Return ``cell`` made safe to open in a spreadsheet.

    Args:
        cell: The text of one cell, before quoting.

    Returns:
        The cell with a leading apostrophe when it starts with ``=``, ``+``,
        ``-``, ``@``, a tab or a carriage return; otherwise unchanged.
    """
    return f"'{cell}" if cell.startswith(FORMULA_STARTS) else cell
