"""Show text documents in the QML text panes."""

from PySide6.QtCore import QObject
from PySide6.QtGui import QTextDocument
from PySide6.QtQuick import QQuickItem, QQuickTextDocument


def attach_document(root: QObject, document: QTextDocument, name: str) -> QQuickTextDocument:
    """Show a document in the text area `<name>_text`.

    Keep the result: the Python wrapper of the document dies with it.
    """
    area = root.findChild(QQuickItem, f"{name}_text")
    assert area is not None, name
    # Qt Quick skips paragraphs outside the view only for texts set through QML.
    area.setFlag(QQuickItem.Flag.ItemObservesViewport, True)
    quick_document = area.property("textDocument")
    document.setDefaultFont(area.property("font"))
    # The text area has its own margins and would not expect more.
    document.setDocumentMargin(0)
    # Qt counts the margin as a step that the user could undo.
    document.clearUndoRedoStacks()
    quick_document.setTextDocument(document)
    return quick_document
