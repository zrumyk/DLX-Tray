pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The choices for AI that are needed less often. Nothing here sends a request, apart from the search for terms.
Popup {
    id: panel

    required property var tools
    required property var prices
    // Another page can open under it, for example with a dropped file.
    readonly property string page: tools.page
    // Where the panel begins in the window, which limits its height.
    property real upperEdge: 0
    readonly property real room: (Overlay.overlay?.height ?? Infinity) - upperEdge - Theme.gap

    width: 372
    height: Math.min(implicitHeight, room)
    padding: Theme.gapLarge
    topPadding: 14
    bottomPadding: 14
    transformOrigin: Popup.TopRight
    enter: PopupIn {}
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
    onAboutToShow: {
        upperEdge = parent.mapToItem(null, 0, y).y;
        // Every page has its own words.
        context.text = tools.style_context;
    }
    onPageChanged: close()
    onVisibleChanged: if (visible)
        deep.takeFocus()

    background: Rectangle {
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.control
    }

    component Choice: RowLayout {
        id: choice

        property alias name: toggle.objectName
        property string title
        property string details
        property bool chosen: false

        signal changed(bool chosen)

        function takeFocus(): void {
            toggle.forceActiveFocus(Qt.PopupFocusReason);
        }

        Layout.fillWidth: true
        spacing: Theme.gap

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2

            ThemedText {
                Layout.fillWidth: true
                text: choice.title
                font.weight: Font.DemiBold
                Accessible.ignored: true
            }
            ThemedText {
                Layout.fillWidth: true
                text: choice.details
                color: Theme.muted
                font.pixelSize: Theme.noteText
                wrapMode: Text.Wrap
                Accessible.ignored: true
            }
        }
        ToggleSwitch {
            id: toggle
            Layout.alignment: Qt.AlignTop
            Layout.preferredWidth: 40
            Layout.topMargin: -6
            enabled: panel.tools.can_change
            accent: Theme.ai
            accentInk: Theme.aiInk
            checked: choice.chosen
            Accessible.name: choice.title
            Accessible.description: choice.details
            onToggled: {
                choice.changed(checked);
                checked = Qt.binding(() => choice.chosen);
            }
        }
    }

    contentItem: Flickable {
        objectName: "ai_more_panel_content"
        implicitHeight: content.implicitHeight
        contentHeight: content.implicitHeight
        clip: contentHeight > height
        boundsBehavior: Flickable.StopAtBounds
        Accessible.role: Accessible.Dialog
        Accessible.name: qsTr("More choices for AI")
        ScrollBar.vertical: ScrollBar {}

        ColumnLayout {
            id: content
            width: parent.width
            spacing: 14

            Choice {
                id: deep
                name: "ai_deep"
                title: qsTr("More careful")
                details: panel.visible ? panel.prices.deep_note : ""
                chosen: panel.tools.deep
                onChanged: chosen => panel.tools.set_deep(chosen)
            }
            Choice {
                name: "ai_editorial"
                title: qsTr("Editorial check")
                details: panel.visible ? panel.prices.check_note : ""
                chosen: panel.tools.editorial_check
                onChanged: chosen => panel.tools.set_editorial_check(chosen)
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 6

                ThemedText {
                    text: qsTr("What the text is about")
                    font.weight: Font.DemiBold
                    Accessible.ignored: true
                }
                InputField {
                    id: context
                    objectName: "ai_context"
                    Layout.fillWidth: true
                    enabled: panel.tools.can_change
                    placeholderText: qsTr("For example: a formal letter to an editor")
                    Accessible.name: qsTr("What the text is about")
                    validator: RegularExpressionValidator {
                        regularExpression: /.{0,200}/
                    }
                    onTextEdited: panel.tools.set_style_context(text)
                }
            }
            RowLayout {
                // The short text of an image has no terms of its own.
                visible: panel.tools.page !== "images"
                spacing: Theme.gap

                ActionButton {
                    objectName: "ai_extract"
                    enabled: panel.tools.can_extract
                    text: qsTr("Find terms…")
                    hint: qsTr("Finds the terms of this text with an own request, so you can check them before the translation.")
                    onClicked: {
                        panel.close();
                        panel.tools.extract_terms();
                    }
                }
                ThemedText {
                    objectName: "ai_extract_price"
                    Layout.fillWidth: true
                    text: panel.visible ? panel.prices.search_note : ""
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    wrapMode: Text.Wrap
                }
            }
            Rectangle {
                visible: today.count > 0
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            ColumnLayout {
                visible: today.count > 0
                spacing: 4

                Repeater {
                    id: today
                    model: panel.prices.today

                    ThemedText {
                        required property string modelData

                        objectName: "ai_today"
                        text: modelData
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                }
            }
        }
    }
}
