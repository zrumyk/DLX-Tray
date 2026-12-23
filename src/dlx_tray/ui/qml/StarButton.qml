import QtQuick

// Saves a translation, or removes it from the saved ones.
ActionButton {
    id: star

    property bool saved: false
    // Only the star, for a narrow place.
    property bool bare: false
    readonly property string label: saved ? qsTr("Saved") : qsTr("Save")

    glyph: saved ? "\uE735" : "\uE734"
    glyphColor: saved ? Theme.accent : Theme.ink
    text: bare ? "" : label
    hint: saved ? qsTr("Remove from saved translations") : qsTr("Keep this translation in Saved")
    Accessible.name: bare ? hint : label
    // Screen readers read this state. Only `saved` decides it.
    checkable: true
    checked: saved
    onToggled: checked = Qt.binding(() => saved)
    // Room for the longer label, so the neighbours keep their place.
    implicitWidth: bare ? 40 : Math.max(savedWidth.advanceWidth, saveWidth.advanceWidth) + 16 + Theme.gap + leftPadding + rightPadding + 2

    TextMetrics {
        id: savedWidth
        font.family: Theme.textFont
        font.pixelSize: Theme.bodyText
        text: qsTr("Saved")
    }
    TextMetrics {
        id: saveWidth
        font: savedWidth.font
        text: qsTr("Save")
    }
}
