import QtQuick
import QtQuick.Controls.Basic

// Shows a picture as large as it fits. It can be enlarged and moved.
FocusScope {
    id: view

    // The usual picture, and all pixels of a large one for a view that shows them.
    property string source
    property string largeSource
    // The size of the whole picture in its own pixels.
    property size pixels
    property string description
    // One is a pixel of the picture for each pixel of the screen.
    property real magnification: fit
    property bool fitted: true
    readonly property real naturalWidth: Math.max(1, pixels.width / Screen.devicePixelRatio)
    readonly property real naturalHeight: Math.max(1, pixels.height / Screen.devicePixelRatio)
    // A small picture is not enlarged by itself.
    readonly property real fit: Math.min(1, width / naturalWidth, height / naturalHeight)
    readonly property real largest: Math.max(8, 2 * fit)
    readonly property bool canGrow: magnification < largest
    readonly property bool canShrink: magnification > fit
    readonly property int percent: Math.round(100 * magnification)

    onFitChanged: if (fitted || magnification < fit) showAll()
    onSourceChanged: if (!source) showAll()

    function showAll(): void {
        fitted = true;
        magnification = fit;
        flick.contentX = flick.contentY = 0;
    }
    // Keeps the point of the picture under the pointer, or in the middle.
    function zoom(factor: real, x: real, y: real): void {
        const wanted = Math.max(fit, Math.min(largest, magnification * factor));
        if (wanted === magnification)
            return;
        const left = (flick.contentX + x - picture.x) / magnification;
        const top = (flick.contentY + y - picture.y) / magnification;
        fitted = wanted === fit;
        magnification = wanted;
        flick.contentX = bounded(left * magnification + picture.x - x, flick.contentWidth - flick.width);
        flick.contentY = bounded(top * magnification + picture.y - y, flick.contentHeight - flick.height);
    }
    function step(factor: real): void {
        zoom(factor, width / 2, height / 2);
    }
    function bounded(position: real, last: real): real {
        return Math.max(0, Math.min(last, position));
    }
    function move(x: real, y: real): void {
        flick.contentX = bounded(flick.contentX + x, flick.contentWidth - flick.width);
        flick.contentY = bounded(flick.contentY + y, flick.contentHeight - flick.height);
    }

    activeFocusOnTab: source
    Accessible.role: Accessible.Graphic
    Accessible.name: description
    Accessible.focusable: true
    Keys.onPressed: event => {
        const step = 60;
        const moves = {
            [Qt.Key_Left]: [-step, 0],
            [Qt.Key_Right]: [step, 0],
            [Qt.Key_Up]: [0, -step],
            [Qt.Key_Down]: [0, step],
            [Qt.Key_PageUp]: [0, -height],
            [Qt.Key_PageDown]: [0, height]
        };
        const wanted = moves[event.key];
        if (wanted)
            move(wanted[0], wanted[1]);
        event.accepted = wanted !== undefined;
    }

    Flickable {
        id: flick
        objectName: "image_view"
        anchors.fill: parent
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        contentWidth: Math.max(width, view.naturalWidth * view.magnification)
        contentHeight: Math.max(height, view.naturalHeight * view.magnification)
        // Above the area that moves the picture.
        ScrollBar.vertical: ScrollBar {
            parent: view
            z: 1
            anchors.right: parent.right
            height: parent.height
        }
        ScrollBar.horizontal: ScrollBar {
            parent: view
            z: 1
            anchors.bottom: parent.bottom
            width: parent.width
        }

        Image {
            id: picture
            objectName: "image_preview"
            x: Math.max(0, (flick.width - width) / 2)
            y: Math.max(0, (flick.height - height) / 2)
            width: view.naturalWidth * view.magnification
            height: view.naturalHeight * view.magnification
            source: view.source
            cache: false
            // Sharp points when it is shown larger than it is.
            smooth: view.magnification < 3
            mipmap: true

            Image {
                objectName: "image_large"
                anchors.fill: parent
                // Only a view that shows more than the usual pixels needs the large picture.
                source: view.largeSource && picture.sourceSize.width > 0 && picture.width * Screen.devicePixelRatio > 1.1 * picture.sourceSize.width ? view.largeSource : ""
                asynchronous: true
                cache: false
                mipmap: true
            }
        }
    }
    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton
        cursorShape: view.canShrink ? (pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor) : Qt.ArrowCursor
        property point last
        onPressed: mouse => {
            last = Qt.point(mouse.x, mouse.y);
            view.forceActiveFocus(Qt.MouseFocusReason);
        }
        onPositionChanged: mouse => {
            view.move(last.x - mouse.x, last.y - mouse.y);
            last = Qt.point(mouse.x, mouse.y);
        }
        onDoubleClicked: mouse => {
            if (view.fitted)
                view.zoom(Math.max(1, 2 * view.magnification) / view.magnification, mouse.x, mouse.y);
            else
                view.showAll();
        }
        onWheel: wheel => {
            const turned = wheel.angleDelta.y || wheel.angleDelta.x;
            if (wheel.modifiers & Qt.ControlModifier)
                view.zoom(Math.pow(1.25, turned / 120), wheel.x, wheel.y);
            else if (wheel.modifiers & Qt.ShiftModifier)
                view.move(-turned, 0);
            else
                view.move(-wheel.angleDelta.x, -wheel.angleDelta.y);
        }
    }
    Rectangle {
        visible: view.activeFocus && Theme.showsFocus
        anchors.fill: parent
        color: "transparent"
        border.width: Theme.focusWidth
        border.color: Theme.ink
        radius: Theme.radius
    }
}
