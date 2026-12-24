pragma ComponentBehavior: Bound
import QtQuick

// An own drawing for each kind of file, without the logos of other companies.
// While a file is translated the drawing fills from the top.
Item {
    id: art
    property string kind: "docx"
    // From 0 to 1.
    property real filled: 1
    // A finished translation gets a tick.
    property bool translated: false
    readonly property color ink: Theme.fileInks[kind]
    readonly property bool wide: kind === "pptx" || kind === "srt"
    // The page has the same area in both shapes.
    readonly property real side: Math.min(height, wide ? width / 1.3 : width / 0.78)
    readonly property real pageWidth: wide ? side * 1.2 : side * 0.76
    readonly property real pageHeight: wide ? side * 0.8 : side

    component Bar: Rectangle { height: 3.6 * art.side / 100; radius: height / 2; color: art.ink; opacity: 0.45 }
    component Page: Rectangle {
        id: page
        readonly property real unit: art.side / 100
        width: art.pageWidth
        height: art.pageHeight
        radius: 5 * unit
        color: Theme.surface
        border.width: Math.max(1.5, 1.6 * unit)
        border.color: art.ink

        // Lines of a text: Word, PDF, Markdown and plain text.
        Column {
            visible: ["docx", "pdf", "md", "txt"].includes(art.kind)
            x: 11 * page.unit
            y: 13 * page.unit
            width: parent.width - 2 * x
            spacing: 5 * page.unit
            Row {
                visible: art.kind === "md"
                spacing: 4 * page.unit
                Text { text: "#"; font.family: Theme.textFont; font.pixelSize: 15 * page.unit; font.bold: true; color: art.ink; height: 11 * page.unit; verticalAlignment: Text.AlignVCenter }
                Rectangle { anchors.verticalCenter: parent.verticalCenter; width: 26 * page.unit; height: 6 * page.unit; radius: height / 2; color: art.ink }
            }
            Rectangle { visible: art.kind === "docx"; width: 34 * page.unit; height: 6 * page.unit; radius: height / 2; color: art.ink }
            Rectangle { visible: art.kind === "pdf"; width: parent.width; height: 20 * page.unit; radius: 2 * page.unit; color: art.ink; opacity: 0.25 }
            Repeater {
                model: art.kind === "txt" ? [1, 0.92, 0.7, 1, 0.84] : [1, 0.9, 1, 0.6]
                Bar { required property real modelData; width: parent.width * modelData }
            }
        }
        // A slide with a title and a chart.
        Item {
            visible: art.kind === "pptx"
            anchors.fill: parent
            anchors.margins: 10 * page.unit
            Rectangle { width: 46 * page.unit; height: 6 * page.unit; radius: height / 2; color: art.ink }
            Bar { y: 14 * page.unit; width: 34 * page.unit }
            Bar { y: 22 * page.unit; width: 28 * page.unit }
            Row {
                anchors.right: parent.right
                y: 11 * page.unit
                height: 27 * page.unit
                spacing: 3 * page.unit
                Repeater { model: [0.5, 0.8, 1]; Rectangle { required property real modelData; anchors.bottom: parent.bottom; width: 8 * page.unit; height: parent.height * modelData; radius: 1.5 * page.unit; color: art.ink; opacity: 0.35 + 0.35 * modelData } }
            }
        }
        // A table.
        Grid {
            visible: art.kind === "xlsx"
            x: 9 * page.unit
            y: 13 * page.unit
            columns: 3
            spacing: 2 * page.unit
            Repeater { model: 15; Rectangle { required property int index; width: (page.width - 18 * page.unit - 4 * page.unit) / 3; height: 8.5 * page.unit; radius: page.unit; color: art.ink; opacity: index < 3 ? 1 : index % 3 === 0 ? 0.45 : 0.2 } }
        }
        // A picture with subtitles.
        Item {
            visible: art.kind === "srt"
            anchors.fill: parent
            Icon { x: 0; width: parent.width; y: 9 * page.unit; height: 26 * page.unit; text: "\uE768"; size: 20 * page.unit; color: art.ink }
            Rectangle { x: 14 * page.unit; y: 38 * page.unit; width: parent.width - 2 * x; height: 5 * page.unit; radius: height / 2; color: art.ink }
        }
        // The kind in letters, so that the colour is not needed.
        Rectangle {
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 9 * page.unit
            x: -6 * page.unit
            width: label.implicitWidth + 14 * page.unit
            height: 17 * page.unit
            radius: 3 * page.unit
            color: Theme.contrast ? Theme.surface : art.ink
            border.width: Theme.contrast ? 2 : 0
            border.color: art.ink
            Text { id: label; anchors.centerIn: parent; text: art.kind.toUpperCase(); font.family: Theme.displayFont; font.pixelSize: 11.5 * page.unit; font.bold: true; color: Theme.contrast ? art.ink : Theme.surface }
        }
    }
    Page { x: (art.width - width) / 2; y: (art.height - height) / 2; opacity: art.filled < 1 ? 0.28 : 1 }
    Item {
        visible: art.filled > 0 && art.filled < 1
        x: 0
        y: (art.height - art.pageHeight) / 2
        width: art.width
        height: art.pageHeight * art.filled
        clip: true
        Page { x: (art.width - width) / 2 }
    }
    Rectangle {
        visible: art.translated
        x: (art.width + art.pageWidth) / 2 - width * 0.62
        y: (art.height - art.pageHeight) / 2 - height * 0.38
        width: 34
        height: 34
        radius: 17
        color: Theme.accent
        border.width: 3
        border.color: Theme.fileGrounds[art.kind]
        Icon { anchors.centerIn: parent; text: "\uE73E"; size: 15; color: Theme.accentInk }
    }
}
