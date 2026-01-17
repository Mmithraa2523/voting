import cv2
import numpy as np
import os
import base64
from PIL import Image
import io
from typing import List, Tuple, Optional, Dict
import json

try:
    from deepface import DeepFace
    DEEPFACE_AVAILABLE = True
except ImportError:
    DEEPFACE_AVAILABLE = False
    print("WARNING: DeepFace not installed. Using fallback face encoding method.")

try:
    import openai
    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False

try:
    import google.generativeai as genai
    GENAI_AVAILABLE = True
except ImportError:
    GENAI_AVAILABLE = False

class FaceService:
    def __init__(self, threshold: float = 0.15):
        """
        Best threshold for VGG-Face cosine distance: 0.28 – 0.35
        """
        self.threshold = threshold

        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        self.face_cascade = cv2.CascadeClassifier(cascade_path)

        if self.face_cascade.empty():
            raise Exception("Haarcascade file not loaded!")

    def detect_faces(self, image: np.ndarray):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        faces = self.face_cascade.detectMultiScale(gray, 1.1, 5)
        if isinstance(faces, tuple):
            return []
        return faces

    def assess_face_quality(self, image: np.ndarray) -> Tuple[bool, str, float]:
        """Assess face image quality before encoding"""
        try:
            # Check image brightness
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            brightness = np.mean(gray)

            if brightness < 40:
                return False, "Image too dark. Please ensure good lighting.", 0.0
            if brightness > 220:
                return False, "Image overexposed. Reduce lighting.", 0.0

            # Check image sharpness using Laplacian variance
            laplacian_var = cv2.Laplacian(gray, cv2.CV_64F).var()

            if laplacian_var < 15:
                return False, "Image too blurry. Hold camera steady.", 0.0

            # Check if face is detected and properly sized
            faces = self.detect_faces(image)
            if not faces:
                return False, "No face detected. Position face in center.", 0.0

            # Get largest face
            largest_face = max(faces, key=lambda f: f[2] * f[3])
            x, y, w, h = largest_face

            # Face should be at least 120x120 pixels for good quality
            if w < 120 or h < 120:
                return False, "Face too small. Move closer to camera.", 0.0

            # Calculate quality score (0-1)
            brightness_score = 1.0 - abs(brightness - 128) / 128.0
            sharpness_score = min(laplacian_var / 500.0, 1.0)
            size_score = min(w * h / (300 * 300), 1.0)

            quality_score = (brightness_score + sharpness_score + size_score) / 3.0

            if quality_score < 0.3:
                return False, f"Image quality too low ({quality_score:.2f}). Improve lighting and focus.", quality_score

            return True, "Good quality", quality_score

        except Exception as e:
            print(f"Quality assessment error: {e}")
            return True, "Unable to assess quality", 0.5

    def preprocess_face(self, image: np.ndarray):
        faces = self.detect_faces(image)

        if len(faces) == 0:
            return None

        # Select largest face
        x, y, w, h = max(faces, key=lambda f: f[2] * f[3])

        margin = int(0.2 * min(w, h))

        x1 = max(0, x - margin)
        y1 = max(0, y - margin)
        x2 = min(image.shape[1], x + w + margin)
        y2 = min(image.shape[0], y + h + margin)

        face_img = image[y1:y2, x1:x2]

        if face_img.size == 0:
            return None

        # Resize to DeepFace standard input
        face_img = cv2.resize(face_img, (224, 224))

        return face_img

    def encode_face(self, image: np.ndarray) -> Optional[np.ndarray]:
        try:
            face_img = self.preprocess_face(image)

            if face_img is None:
                print("No face detected")
                return None

            embedding_objs = DeepFace.represent(
                img_path=face_img,
                model_name="ArcFace",
                enforce_detection=False,
                detector_backend="skip",
                align=False
            )

            if embedding_objs and len(embedding_objs) > 0:
                return np.array(embedding_objs[0]["embedding"])

            return None

        except Exception as e:
            print("Encoding error:", e)
            return None


    def _extract_custom_encoding(self, image: np.ndarray) -> Optional[np.ndarray]:
        """Fallback custom face encoding method"""
        try:
            faces = self.detect_faces(image)
            if not faces:
                return None

            # Use the largest face
            largest_face = max(faces, key=lambda f: f[2] * f[3])
            return self.extract_face_features(image, largest_face)
        except Exception as e:
            print(f"Custom encoding error: {e}")
            return None

    def extract_face_features(self, image: np.ndarray, face_box: Tuple[int, int, int, int]) -> np.ndarray:
        """Extract enhanced face features to create 128-D encoding"""
        x, y, w, h = face_box
        face_roi = image[y:y+h, x:x+w]

        # Convert to grayscale for feature extraction
        gray_face = cv2.cvtColor(face_roi, cv2.COLOR_BGR2GRAY)

        # Resize to standard size (larger for better features)
        resized_face = cv2.resize(gray_face, (128, 128))

        # Normalize lighting
        normalized_face = cv2.equalizeHist(resized_face)

        # Extract multiple features to create 128-D encoding
        all_features = []

        # 1. Regional Histogram features (32 features: 4x4 grid, 2 bins each)
        for i in range(4):
            for j in range(4):
                region = normalized_face[i*32:(i+1)*32, j*32:(j+1)*32]
                hist = cv2.calcHist([region], [0], None, [2], [0, 256])
                all_features.extend(hist.flatten().tolist())

        # 2. Enhanced LBP features (64 features)
        lbp_features = self._compute_enhanced_lbp(normalized_face)
        all_features.extend(lbp_features)

        # 3. HOG-like gradient features (32 features: 4x4 grid, 2 bins each)
        sobelx = cv2.Sobel(normalized_face, cv2.CV_64F, 1, 0, ksize=3)
        sobely = cv2.Sobel(normalized_face, cv2.CV_64F, 0, 1, ksize=3)
        magnitude = np.sqrt(sobelx**2 + sobely**2)

        for i in range(4):
            for j in range(4):
                region = magnitude[i*32:(i+1)*32, j*32:(j+1)*32]
                all_features.append(np.mean(region))
                all_features.append(np.std(region))

        # Convert to numpy array and ensure exactly 128 features
        feature_array = np.array(all_features[:128])
        if len(feature_array) < 128:
            feature_array = np.pad(feature_array, (0, 128 - len(feature_array)))

        # Normalize the feature vector
        norm = np.linalg.norm(feature_array)
        if norm > 0:
            feature_array = feature_array / norm

        return feature_array

    def _compute_enhanced_lbp(self, image: np.ndarray) -> List[float]:
        """Compute enhanced Local Binary Pattern features"""
        h, w = image.shape
        features = []

        # Sample 64 points for better discrimination
        step = 8
        for i in range(step, h-step, step):
            for j in range(step, w-step, step):
                center = int(image[i, j])
                # Check 8 neighbors
                pattern = 0
                for idx, (di, dj) in enumerate([(-1,-1), (-1,0), (-1,1), (0,1), (1,1), (1,0), (1,-1), (0,-1)]):
                    if int(image[i+di, j+dj]) >= center:
                        pattern |= (1 << idx)
                features.append(pattern / 255.0)
                if len(features) >= 64:
                    return features

        # Pad if needed
        while len(features) < 64:
            features.append(0.0)

        return features[:64]

    def encode_face_from_base64(self, base64_image: str):
        try:
            if "," in base64_image:
                base64_image = base64_image.split(",")[1]

            image_data = base64.b64decode(base64_image)
            image = Image.open(io.BytesIO(image_data)).convert("RGB")

            cv_image = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2BGR)

            return self.encode_face(cv_image)

        except Exception as e:
            print("Base64 decode error:", e)
            return None
        
    def compare_encodings(self, enc1: np.ndarray, enc2: np.ndarray) -> float:
        if enc1 is None or enc2 is None:
            return 1.0

        enc1_norm = np.linalg.norm(enc1)
        enc2_norm = np.linalg.norm(enc2)

        if enc1_norm == 0 or enc2_norm == 0:
            return 1.0

        enc1 = enc1 / enc1_norm
        enc2 = enc2 / enc2_norm

        cosine_similarity = np.dot(enc1, enc2)
        distance = (1 - cosine_similarity) / 2

        return float(distance)

    def verify_face(self, known_encodings: List[np.ndarray], test_encoding: np.ndarray):

        if test_encoding is None or len(known_encodings) == 0:
            return False, 1.0

        min_distance = 1.0

        for known in known_encodings:
            dist = self.compare_encodings(known, test_encoding)
            min_distance = min(min_distance, dist)

        is_match = min_distance < self.threshold

        print("Distance:", round(min_distance, 4))
        print("Threshold:", self.threshold)
        print("Match:", is_match)

        return is_match, min_distance

    def ai_liveness_detection(self, base64_image: str) -> Dict[str, any]:
        """Use AI (OpenAI or Gemini) to detect if image is a real person (liveness detection)"""
        try:
            # Try OpenAI first
            if self.openai_key and OPENAI_AVAILABLE:
                return self._openai_liveness_check(base64_image)
            # Fallback to Gemini
            elif self.gemini_key and GENAI_AVAILABLE:
                return self._gemini_liveness_check(base64_image)
            else:
                # No AI available - indicate liveness check is skipped, will rely on face matching only
                return {"is_live": None, "confidence": 0.0, "reason": "AI liveness detection not configured - skipping liveness check, using face matching only", "ai_available": False}
        except Exception as e:
            print(f"AI liveness detection error: {e}")
            # On error, skip liveness check and rely on face matching
            return {"is_live": None, "confidence": 0.0, "reason": f"AI liveness error: {str(e)} - skipping liveness check", "ai_available": False}

    def _openai_liveness_check(self, base64_image: str) -> Dict[str, any]:
        """Use OpenAI Vision to check for liveness"""
        if not OPENAI_AVAILABLE:
            return {"is_live": None, "confidence": 0.0, "reason": "OpenAI not available", "ai_available": False}

        try:
            # Remove data URL prefix if present
            if ',' in base64_image:
                base64_image = base64_image.split(',')[1]

            response = openai.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Analyze this image carefully. Is this a real human face (live person) or a fake/spoofed image (photo, screen, printed image, mask)? Answer with ONLY 'REAL' or 'FAKE' followed by a brief reason."
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{base64_image}"
                                }
                            }
                        ]
                    }
                ],
                max_tokens=100
            )

            result = response.choices[0].message.content.strip()
            is_live = "REAL" in result.upper()

            return {
                "is_live": is_live,
                "confidence": 0.9 if is_live else 0.1,
                "reason": result,
                "ai_available": True
            }
        except Exception as e:
            print(f"OpenAI liveness check error: {e}")
            return {"is_live": None, "confidence": 0.0, "reason": f"OpenAI error: {str(e)} - skipping liveness check", "ai_available": False}

    def _gemini_liveness_check(self, base64_image: str) -> Dict[str, any]:
        """Use Gemini Vision to check for liveness"""
        if not GENAI_AVAILABLE:
            return {"is_live": None, "confidence": 0.0, "reason": "Gemini not available", "ai_available": False}

        try:
            # Remove data URL prefix if present
            if ',' in base64_image:
                base64_image = base64_image.split(',')[1]

            # Decode base64 to bytes
            image_data = base64.b64decode(base64_image)

            model = genai.GenerativeModel('gemini-1.5-flash')

            response = model.generate_content([
                "Analyze this image carefully. Is this a real human face (live person) or a fake/spoofed image (photo, screen, printed image, mask)? Answer with ONLY 'REAL' or 'FAKE' followed by a brief reason.",
                {"mime_type": "image/jpeg", "data": base64_image}
            ])

            result = response.text.strip()
            is_live = "REAL" in result.upper()

            return {
                "is_live": is_live,
                "confidence": 0.9 if is_live else 0.1,
                "reason": result,
                "ai_available": True
            }
        except Exception as e:
            print(f"Gemini liveness check error: {e}")
            return {"is_live": None, "confidence": 0.0, "reason": f"Gemini error: {str(e)} - skipping liveness check", "ai_available": False}

    def save_image_from_base64(self, base64_image: str, filepath: str) -> bool:
        """Save base64 image to file"""
        try:
            # Remove data URL prefix if present
            if ',' in base64_image:
                base64_image = base64_image.split(',')[1]

            # Decode and save
            image_data = base64.b64decode(base64_image)

            with open(filepath, 'wb') as f:
                f.write(image_data)

            return True

        except Exception as e:
            print(f"Error saving image: {e}")
            return False

    def detect_blink(self, image1: np.ndarray, image2: np.ndarray) -> bool:
        """Simple blink detection by comparing eye regions"""
        try:
            gray1 = cv2.cvtColor(image1, cv2.COLOR_BGR2GRAY)
            gray2 = cv2.cvtColor(image2, cv2.COLOR_BGR2GRAY)

            eyes1 = self.eye_cascade.detectMultiScale(gray1)
            eyes2 = self.eye_cascade.detectMultiScale(gray2)

            # Simple heuristic: significant change in number of detected eyes
            return len(eyes1) != len(eyes2) and abs(len(eyes1) - len(eyes2)) >= 2

        except Exception:
            return False