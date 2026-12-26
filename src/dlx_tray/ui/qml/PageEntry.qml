import QtQuick
import QtQuick.Controls.Basic

// An entry of the bar: a text, or an icon when the texts do not fit.
AbstractButton {
    id: entry

    property string glyph
    // Whether only the icon is shown.
    property bool collapsed: false
    // Whether this page translates with AI.
    property bool ai: false
    // Whether a translation on this page waits for an answer.
    property bool asks: false
    readonly property bool framed: activeFocus && Theme.showsFocus
    readonly property real fullWidth: widest.advanceWidth + 2 * Theme.gapMedium + (ai ? Theme.aiSignWidth : 0)
    readonly property color ink: Theme.barText(entry.Window.active, checked)

    implicitWidth: collapsed ? Theme.entryWidth : fullWidth
    implicitHeight: Theme.barHeight
    opacity: enabled ? 1 : Theme.disabledOpacity
    Accessible.role: Accessible.PageTab
    Accessible.name: asks ? qsTr("%1, waits for an answer").arg(text) : ai ? qsTr("%1, with AI").arg(text) : text
    Accessible.selected: checked
    Keys.onReturnPressed: event => press(event)
    Keys.onEnterPressed: event => press(event)

    function press(event: var): void {
        // Ctrl+Enter translates.
        if (event.modifiers & ~Qt.KeypadModifier)
            event.accepted = false;
        else if (!event.isAutoRepeat)
            click();
    }

    ToolTip.visible: collapsed && (hovered || visualFocus)
    ToolTip.delay: 600
    ToolTip.text: Accessible.name

    // The entry keeps its width when its text becomes bold.
    TextMetrics {
        id: widest
        font.family: Theme.textFont
        font.pixelSize: Theme.bodyText
        font.weight: Font.DemiBold
        text: entry.text
    }
    contentItem: Item {
        Icon {
            visible: entry.collapsed
            anchors.centerIn: parent
            text: entry.glyph
            color: entry.ink
        }
        ThemedText {
            visible: !entry.collapsed
            anchors.centerIn: parent
            anchors.horizontalCenterOffset: entry.ai ? -Theme.aiSignWidth / 2 : 0
            text: entry.text
            color: entry.ink
            font.weight: entry.checked ? Font.DemiBold : Font.Normal
            Accessible.ignored: true
        }
        AiSign {
            objectName: "ai_sign"
            visible: entry.ai
            asks: entry.asks
            small: entry.collapsed
            x: entry.collapsed ? parent.width / 2 : parent.width - width - 9
            y: entry.collapsed ? 8 : (parent.height - height) / 2
        }
    }
    background: Item {
        Rectangle {
            anchors.fill: parent
            anchors.margins: 7
            anchors.leftMargin: 2
            anchors.rightMargin: 2
            radius: Theme.radius
            color: entry.hovered && entry.enabled ? Theme.barHover : "transparent"
            border.width: entry.framed ? Theme.focusWidth : entry.hovered && Theme.contrast ? 1 : 0
            border.color: Theme.barInk
        }
    }
}
