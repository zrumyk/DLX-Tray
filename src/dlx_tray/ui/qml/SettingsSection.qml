import QtQuick
import QtQuick.Layouts

Rectangle {
    id: section

    property string name
    property string title: name
    default property alias rows: content.data

    Layout.fillWidth: true
    implicitHeight: content.implicitHeight + 2 * Theme.gapLarge
    radius: Theme.panelRadius
    color: Theme.surface
    border.color: Theme.line
    Accessible.role: Accessible.Grouping
    Accessible.name: title

    ColumnLayout {
        id: content
        x: Theme.gapLarge
        y: Theme.gapLarge
        width: parent.width - 2 * x
        spacing: Theme.gapMedium

        ThemedText {
            text: section.title
            font.pixelSize: Theme.headingText
            font.weight: Font.DemiBold
            Accessible.role: Accessible.Heading
        }
    }
}
