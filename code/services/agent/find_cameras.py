"""Open each camera index for a moment so you can see which one is which."""
import cv2

for i in range(5):
    cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
    ok, frame = cap.read() if cap.isOpened() else (False, None)
    if not ok:
        print(f"camera {i}: not found")
        cap.release()
        continue
    h, w = frame.shape[:2]
    print(f"camera {i}: OK ({w}x{h})  -> look at the window, press any key for the next one")
    cv2.putText(frame, f"camera {i}", (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (0, 255, 255), 3)
    cv2.imshow("which camera?", frame)
    cv2.waitKey(0)
    cv2.destroyAllWindows()
    cap.release()
