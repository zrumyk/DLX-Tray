import QtQuick

// The line where the user types. As high as the letters, while that of Qt fills the whole line of text.
Item {
    id: caret

    // From the editor that the line belongs to.
    required property bool shown
    required property font textFont
    property string name
    readonly property int flashTime: Application.styleHints.cursorFlashTime
    property bool lit: true

    width: 1
    visible: shown

    // It stays lit while the user types.
    function wake(): void {
        lit = true;
        if (flash.running)
            flash.restart();
    }
    onXChanged: wake()
    onYChanged: wake()
    onVisibleChanged: wake()

    FontMetrics {
        id: metrics
        font: caret.textFont
    }
    Timer {
        id: flash
        interval: Math.max(1, caret.flashTime / 2)
        // Windows can turn the flashing off.
        running: caret.visible && caret.flashTime > 0 && caret.Window.active
        repeat: true
        onTriggered: caret.lit = !caret.lit
    }
    Rectangle {
        objectName: caret.name

        readonly property real letters: metrics.tightBoundingRect("H").height

        visible: caret.lit
        y: Math.max(0, metrics.ascent - letters - Theme.caretOverhang)
        // Whole pixels, or the line would be thicker in some places than in others.
        width: Math.max(1, Math.round(Theme.caretWidth * Screen.devicePixelRatio)) / Screen.devicePixelRatio
        height: Math.min(caret.height - y, letters + 2 * Theme.caretOverhang)
        color: Theme.ink
    }
}
