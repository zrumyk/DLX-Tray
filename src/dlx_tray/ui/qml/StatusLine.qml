import QtQuick
import QtQuick.Layouts

Rectangle {
    id: line

    required property var status
    required property var translation

    implicitHeight: Theme.statusHeight
    color: Theme.canvas

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 20
        anchors.rightMargin: 20
        spacing: Theme.gap

        Icon {
            size: 13
            text: line.status.tone === "ready" ? "\uE73E" : line.status.tone === "wait" ? "\uE916" : "\uE946"
            color: line.status.tone === "ready" ? Theme.accent : line.status.tone === "wait" ? Theme.warn : Theme.muted
        }
        ElidedText {
            objectName: "status_text"
            Layout.fillWidth: true
            Layout.minimumWidth: 150
            text: line.status.text
            font.pixelSize: Theme.noteText
            Accessible.role: Accessible.StatusBar
            Accessible.name: text
        }
        ActionButton {
            objectName: "start_dlx"
            visible: line.status.dlx_start_offered
            Layout.preferredHeight: 24
            quiet: true
            text: qsTr("Start DLX")
            onClicked: line.status.start_dlx()
        }
        ActionButton {
            objectName: "add_api_key"
            visible: line.status.key_offered
            Layout.preferredHeight: 24
            quiet: true
            text: qsTr("Add DeepL API key…")
            onClicked: line.translation.open_key_settings()
        }
        ElidedText {
            objectName: "status_details"
            Layout.maximumWidth: line.width * 0.35
            text: line.status.details
            color: Theme.muted
            font.pixelSize: Theme.noteText
        }
    }
    Connections {
        target: line.status

        property string announced

        function onChanged(): void {
            if (line.status.message && line.status.message !== announced)
                line.Accessible.announce(line.status.message);
            announced = line.status.message;
        }
    }
}
