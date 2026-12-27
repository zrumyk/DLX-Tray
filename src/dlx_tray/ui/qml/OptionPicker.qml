pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

ComboBox {
    id: picker

    property string label
    property string code
    property real listWidth: width
    property real listTop: height + 2
    property real mostListHeight: 380
    readonly property bool framed: activeFocus && Theme.showsFocus

    signal chosen(string code)

    implicitWidth: 220
    implicitHeight: Theme.controlHeight
    textRole: "name"
    valueRole: "code"
    opacity: enabled ? 1 : Theme.disabledOpacity
    // Qt gives screen readers no value of a combo box, so the name tells the choice.
    Accessible.name: displayText ? `${label}: ${displayText}` : label
    onActivated: chosen(currentValue)
    Component.onCompleted: currentIndex = indexOfValue(code)
    onCodeChanged: currentIndex = indexOfValue(code)

    contentItem: ThemedText {
        leftPadding: Theme.gapMedium
        rightPadding: 28
        text: picker.displayText
        elide: Text.ElideRight
        Accessible.ignored: true
    }
    indicator: Icon {
        x: picker.width - width - Theme.gapMedium
        height: picker.height
        text: "\uE70D"
        size: 11
        color: Theme.muted
    }
    background: Rectangle {
        radius: Theme.radius
        color: picker.hovered ? Theme.hover : Theme.surface
        border.width: picker.framed ? Theme.focusWidth : 1
        border.color: picker.framed ? Theme.ink : Theme.control
    }
    delegate: ItemDelegate {
        id: item

        required property var modelData
        required property int index

        width: ListView.view.width
        height: modelData.details ? 46 : 32
        topPadding: modelData.details ? 5 : 0
        bottomPadding: topPadding
        highlighted: picker.highlightedIndex === index
        Accessible.name: modelData.name
        Accessible.description: modelData.details ?? ""

        contentItem: Column {
            ThemedText {
                width: parent.width
                height: item.modelData.details ? 18 : parent.height
                verticalAlignment: Text.AlignVCenter
                text: item.modelData.name
                elide: Text.ElideRight
                font.weight: picker.currentIndex === item.index ? Font.DemiBold : Font.Normal
                Accessible.ignored: true
            }
            ThemedText {
                visible: text
                width: parent.width
                text: item.modelData.details ?? ""
                elide: Text.ElideRight
                color: Theme.muted
                font.pixelSize: Theme.smallText
                Accessible.ignored: true
            }
        }
        background: Rectangle {
            radius: Theme.gapSmall
            color: item.highlighted ? Theme.accentSoft : "transparent"
            border.width: item.highlighted ? Theme.currentFrame : 0
            border.color: Theme.ink
        }
    }
    popup: Popup {
        y: picker.listTop
        width: picker.listWidth
        transformOrigin: Popup.Top
        enter: PopupIn {}
        height: Math.min(contentItem.implicitHeight + 2 * padding, picker.mostListHeight)
        padding: Theme.gapSmall

        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: picker.popup.visible ? picker.delegateModel : null
            currentIndex: picker.highlightedIndex
            ScrollBar.vertical: ScrollBar {
                Accessible.name: picker.label
            }
        }
        background: Rectangle {
            radius: Theme.radius
            color: Theme.surface
            border.color: Theme.control
        }
    }
}
