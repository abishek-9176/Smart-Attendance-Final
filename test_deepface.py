import cv2
import numpy as np
import traceback
from deepface import DeepFace

try:
    # create a dummy image
    img1 = np.zeros((480, 640, 3), dtype=np.uint8)
    img2 = np.zeros((480, 640, 3), dtype=np.uint8)
    
    print("Testing DeepFace.verify...")
    res = DeepFace.verify(img1_path=img1, img2_path=img2, enforce_detection=False, model_name="VGG-Face")
    print("Result:", res)
except Exception as e:
    print("Error occurred:")
    traceback.print_exc()
