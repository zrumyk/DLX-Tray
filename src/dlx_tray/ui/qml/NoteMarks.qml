pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Shapes

// A wavy line below every phrase that has a note, or a sign beside its paragraph.
// It lies behind the text and never changes the document or a copy of it.
Item {
    id: marks

    required property TextEdit words
    required property Flickable view
    required property var notes
    // The part of the text for which marks exist. The rest is made when it comes into sight.
    property real from: 0
    property real to: -1
    property var spots: []

    // The words of a phrase line by line.
    function pieces(note: int, start: int, end: int): list<var> {
        const found = [];
        let at = start;
        while (at < end && found.length < 20) {
            const first = words.positionToRectangle(at);
            const next = Math.min(end, Math.max(at + 1, words.positionAt(words.width, first.y + first.height / 2)));
            let last = words.positionToRectangle(next);
            // After the last word of a line the place is already on the next one, and the space before it is not.
            if (last.y > first.y)
                last = words.positionToRectangle(next - 1);
            const left = Math.min(first.x, last.x);
            if (Math.abs(last.x - first.x) > 1)
                found.push({
                    note,
                    line: true,
                    x: left,
                    y: first.y,
                    width: Math.abs(last.x - first.x),
                    height: first.height
                });
            at = next;
        }
        return found;
    }
    function place(): void {
        from = Math.max(0, view.contentY - view.height);
        to = view.contentY + 2 * view.height;
        const found = [];
        const signs = new Set();
        for (const mark of notes.marks(words.positionAt(0, from), words.positionAt(words.width, to))) {
            if (mark.end > mark.start) {
                found.push(...pieces(mark.note, mark.start, mark.end));
            } else if (!signs.has(mark.start)) {
                signs.add(mark.start);
                const line = words.positionToRectangle(mark.start);
                found.push({
                    note: mark.note,
                    start: mark.start,
                    line: false,
                    x: 6,
                    y: line.y,
                    width: 12,
                    height: line.height
                });
            }
        }
        spots = found;
    }
    // A scroll or a new width asks many times for one picture.
    function placeSoon(): void {
        if (visible)
            soon.restart();
    }

    onVisibleChanged: placeSoon()
    Component.onCompleted: placeSoon()

    Timer {
        id: soon
        interval: 0
        onTriggered: marks.place()
    }
    Connections {
        target: marks.notes
        function onChanged(): void {
            marks.spots = [];
            marks.placeSoon();
            appear.restart();
        }
    }
    Connections {
        target: marks.words
        function onWidthChanged(): void {
            marks.placeSoon();
        }
        function onContentHeightChanged(): void {
            marks.placeSoon();
        }
    }
    Connections {
        target: marks.view
        function onHeightChanged(): void {
            marks.placeSoon();
        }
        function onContentYChanged(): void {
            const view = marks.view;
            if (view.contentY < marks.from || view.contentY + view.height > marks.to)
                marks.placeSoon();
        }
    }
    OpacityAnimator {
        id: appear
        target: marks
        from: 0
        to: 1
        duration: Theme.slow
        easing.type: Easing.OutCubic
    }

    Repeater {
        model: marks.spots

        Item {
            id: spot

            required property var modelData
            readonly property bool chosen: modelData.note === marks.notes.chosen

            objectName: modelData.line ? "note_line" : "note_sign"
            x: modelData.x
            y: modelData.y
            width: modelData.width
            height: modelData.height

            Rectangle {
                visible: spot.chosen
                anchors.fill: parent
                anchors.margins: -2
                anchors.bottomMargin: -3
                radius: 4
                color: Theme.aiSoft
                border.width: Theme.contrast ? 1 : 0
                border.color: Theme.ai
            }
            Loader {
                active: spot.modelData.line
                y: parent.height - 3
                width: parent.width
                height: 5

                // The curve renderer of Qt 6.12 would lose the line after a scroll.
                sourceComponent: Shape {
                    id: wave
                    clip: true
                    layer.enabled: width > 0
                    layer.samples: 4
                    preferredRendererType: Shape.GeometryRenderer

                    ShapePath {
                        strokeColor: Theme.ai
                        strokeWidth: 1.4
                        fillColor: "transparent"

                        PathPolyline {
                            path: {
                                const points = [Qt.point(0, 2.5)];
                                for (let at = 1.5; at <= wave.width; at += 1.5)
                                    points.push(Qt.point(at, 2.5 + 1.6 * Math.sin(at / 2.2)));
                                return points;
                            }
                        }
                    }
                }
            }
            Rectangle {
                visible: !spot.modelData.line
                anchors.centerIn: parent
                width: 12
                height: 12
                radius: 6
                color: Theme.ai

                Text {
                    anchors.centerIn: parent
                    text: "i"
                    color: Theme.aiInk
                    font.family: Theme.textFont
                    font.pixelSize: 9
                    font.weight: Font.Bold
                }
            }
        }
    }
}
