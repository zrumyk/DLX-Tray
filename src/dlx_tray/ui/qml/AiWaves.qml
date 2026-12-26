pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Shapes

// The sign of AI: two ribbons of fine lines that cross, as on a banknote. A gold thread stands for the paid key.
// They move only while the app waits for an answer, and show no progress. Words beside them say the same.
Item {
    id: waves

    property bool moving: false
    property bool paid: false
    // Without its height it is a straight line: something has stopped.
    property bool flat: false
    property real strength: 0.6
    // One wave is as wide in the paths and in the animation, so a turn has no seam.
    readonly property int period: 210
    // Nothing moves where nobody can see it.
    readonly property bool runs: moving && visible && opacity > 0 && Theme.animated && Window.visibility !== Window.Hidden && Window.visibility !== Window.Minimized

    clip: true
    // A contrast theme has words and frames only.
    visible: !Theme.contrast

    // Drawn once into a layer, which then only moves. The curve renderer of Qt 6.12 loses lines that move.
    component Ribbon: Item {
        id: ribbon

        property bool back: false
        property bool gold: false

        width: waves.width + waves.period
        height: waves.height
        layer.enabled: visible && width > waves.period && height > 0
        layer.samples: 4
        transform: Scale {
            origin.y: ribbon.height / 2
            yScale: waves.flat ? 0.03 : 1

            Behavior on yScale {
                NumberAnimation {
                    duration: Theme.slow
                    easing.type: Easing.OutCubic
                }
            }
        }

        XAnimator on x {
            running: waves.runs
            loops: Animation.Infinite
            from: ribbon.back ? 0 : -waves.period
            to: ribbon.back ? -waves.period : 0
            duration: 7000
        }

        Repeater {
            model: ribbon.gold ? 1 : 4

            Shape {
                id: line

                required property int index
                readonly property real shift: ribbon.gold ? (ribbon.back ? 3.2 : 0.8) : (ribbon.back ? 1.6 : 0) + index * 0.32
                readonly property real reach: ribbon.gold ? 0.78 : 1 - index * 0.17

                anchors.fill: parent
                opacity: ribbon.gold ? 1 : 1 - index * 0.12
                preferredRendererType: Shape.GeometryRenderer

                ShapePath {
                    strokeColor: ribbon.gold ? Theme.gold : Theme.ai
                    strokeWidth: 1
                    fillColor: "transparent"

                    PathPolyline {
                        path: {
                            const middle = line.height / 2;
                            const points = [];
                            for (let at = 0; at <= line.width; at += 4)
                                points.push(Qt.point(at, middle + (middle - 1.5) * line.reach * Math.sin(2 * Math.PI * at / waves.period + line.shift)));
                            return points;
                        }
                    }
                }
            }
        }
    }

    component Thread: Ribbon {
        gold: true
        visible: opacity > 0
        opacity: waves.paid ? 0.9 : 0

        Behavior on opacity {
            NumberAnimation {
                duration: 2 * Theme.slow
                easing.type: Easing.OutCubic
            }
        }
    }

    Ribbon {
        opacity: waves.strength
    }
    Ribbon {
        back: true
        opacity: waves.strength
    }
    Thread {}
    Thread {
        back: true
    }
}
