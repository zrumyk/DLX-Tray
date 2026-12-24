pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// A list of languages that is the heading of its sheet.
OptionPicker {
    id: heading

    // What automatic detection found. It stands in the heading instead of "Auto-detect".
    property string detected
    // The room up to the next control.
    property real most: Infinity
    readonly property string shown: detected || displayText
    readonly property string sentence: detected ? qsTr("Detected: %1").arg(detected) : ""
    readonly property string note: !detected ? "" : natural.advanceWidth + longNote.advanceWidth + sides <= most ? longNote.text : qsTr("auto")
    readonly property real sides: 2 * Theme.gap + 28 + (detected ? Theme.gap : 0)
    // The width without a limit, for the glossary button that gives way.
    readonly property real wanted: Math.ceil(natural.advanceWidth + sides + (detected ? longNote.advanceWidth : 0)) + 1

    implicitWidth: Math.min(most, Math.ceil(natural.advanceWidth + sides + (note ? noteText.implicitWidth : 0)) + 1)
    implicitHeight: 38
    // The content leaves room for the arrow itself.
    rightPadding: 0
    listWidth: 260
    Accessible.name: detected ? `${label}: ${displayText}. ${sentence}` : `${label}: ${displayText}`

    ToolTip.visible: hovered && title.truncated && !down
    ToolTip.delay: 600
    ToolTip.text: shown

    TextMetrics {
        id: natural
        font: title.font
        text: heading.shown
    }
    TextMetrics {
        id: longNote
        font.family: Theme.textFont
        font.pixelSize: Theme.noteText
        text: qsTr("detected")
    }
    contentItem: Item {
        ThemedText {
            id: title
            objectName: heading.objectName + "_title"
            x: Theme.gap
            width: Math.min(implicitWidth, parent.width - x - 28 - (noteText.visible ? noteText.implicitWidth + Theme.gap : 0))
            height: parent.height
            text: heading.shown
            elide: Text.ElideRight
            font.family: Theme.displayFont
            font.pixelSize: Theme.readingText
            font.weight: Font.DemiBold
            Accessible.ignored: true
        }
        ThemedText {
            id: noteText
            anchors.left: title.right
            anchors.leftMargin: Theme.gap
            visible: text
            height: parent.height
            text: heading.note
            color: Theme.muted
            font.pixelSize: Theme.noteText
            Accessible.ignored: true
        }
    }
    background: Rectangle {
        radius: Theme.radius
        color: heading.hovered || heading.down ? Theme.hover : "transparent"
        border.width: heading.framed ? Theme.focusWidth : Theme.contrast ? 1 : 0
        border.color: heading.framed ? Theme.ink : Theme.control
    }
}
