import QtQuick
import QtQuick.Layouts

// What a translation with AI waits for, with Cancel beside it.
RowLayout {
    id: row

    required property var work
    required property var operations
    // What else the user should know meanwhile.
    property string remark

    // The work has ended while the keyboard was on Cancel.
    signal ended

    function takeFocus(): void {
        cancel.forceActiveFocus(Qt.OtherFocusReason);
    }

    spacing: Theme.gap
    onVisibleChanged: hand()

    // A file shows its result a moment before the work ends, so either of them can come first.
    function hand(): void {
        if (!visible && parent?.visible && cancel.focus && !work.running)
            ended();
    }

    Connections {
        target: row.work
        function onChanged(): void {
            row.hand();
        }
    }

    // The words change seldom and the seconds often, so only the words are said.
    readonly property string title: work.title
    onTitleChanged: if (visible && title)
        Accessible.announce(title)

    ColumnLayout {
        Layout.fillWidth: true
        spacing: 0

        ElidedText {
            objectName: "ai_work_title"
            Layout.fillWidth: true
            text: row.title
            font.pixelSize: Theme.noteText
            font.weight: Font.DemiBold
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        ElidedText {
            objectName: "ai_work_note"
            Layout.fillWidth: true
            visible: text
            text: row.work.note
            color: Theme.muted
            font.pixelSize: Theme.smallText
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        ElidedText {
            Layout.fillWidth: true
            visible: text
            text: row.remark
            color: Theme.muted
            font.pixelSize: Theme.smallText
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
    }
    ActionButton {
        id: cancel
        objectName: "cancel"
        visible: row.operations.cancellable
        enabled: row.operations.can_cancel
        quiet: true
        raised: true
        text: qsTr("Cancel")
        onClicked: row.operations.cancel()
    }
}
