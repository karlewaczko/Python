"""
RF-DETR IMAGE WATCHER
=====================

Verhalten:
- Beim Start wird das Modell NICHT geladen.
- Bereits vorhandene Bilder im Analyze-Ordner werden NICHT verarbeitet.
- Erst wenn ein NEUES Bild in den Analyze-Ordner kommt:
    1. wird beim ersten Bild das RF-DETR-Modell geladen
    2. das Bild analysiert
    3. ein Ergebnisbild mit Bounding Boxes erstellt
    4. eine CSV mit den erkannten Klassen erstellt
    5. das Originalbild in den Done-Ordner verschoben
- Danach bleibt das Modell geladen.
- Weitere neue Bilder werden direkt analysiert.

Ordner:
    Input:
        C:/YOLO/pics/analyze

    Ergebnisse:
        C:/YOLO/pics/result

    Verarbeitete Originale:
        C:/YOLO/pics/done

Modell:
    C:/YOLO/output-total_v11/checkpoint_best_total.pth

WICHTIG:
Der vorhandene Checkpoint wurde mit dem alten "Large"-Modell trainiert
(hidden_dim=384, DINOv2-Base-Encoder, patch_size=14). Diese Architektur
entspricht in aktuellen rfdetr-Versionen ausschließlich der Klasse
RFDETRLargeDeprecated.

RFDETRLargeDeprecated.from_checkpoint(...) und das generische
RFDETR.from_checkpoint(...) funktionieren dafür NICHT: from_checkpoint(...)
ist ein classmethod, das die Modellklasse (hidden_dim/Encoder) immer selbst
anhand der Checkpoint-Metadaten (model_name / pretrain_weights / Dateiname)
neu errät – unabhängig davon, auf welcher Klasse man from_checkpoint
aufruft. Ohne passende Metadaten errät es für diesen Checkpoint fälschlich
das neue, inkompatible RFDETRLarge (hidden_dim=256, kleinerer Encoder).

Deshalb wird RFDETRLargeDeprecated DIREKT instanziiert:
RFDETRLargeDeprecated(pretrain_weights=str(MODEL_PATH),
trust_checkpoint=True, patch_size=14). Das erzwingt die korrekte
Architektur, und num_classes wird beim Laden automatisch aus dem
Checkpoint übernommen.
"""

from __future__ import annotations

import csv
import gc
import shutil
import threading
import time
from pathlib import Path
from typing import Dict, Optional

import pandas as pd
import torch

from PIL import Image, ImageDraw, ImageFont
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from rfdetr import RFDETRLargeDeprecated


# =============================================================================
# KONFIGURATION
# =============================================================================

ANALYZE_FOLDER = Path(r"C:/YOLO/pics/analyze")

RESULT_FOLDER = Path(r"C:/YOLO/pics/result")

DONE_FOLDER = Path(r"C:/YOLO/pics/done")

MODEL_PATH = Path(
    r"C:/YOLO/output-total_v11/checkpoint_best_total.pth"
)

CLASS_MAP_PATH = Path(
    r"C:/YOLO/Labels_mit_Nummern.xlsx"
)


# Mindest-Confidence
CONFIDENCE = 0.50


# RF-DETR Checkpoint wurde mit Patch Size 14 trainiert
PATCH_SIZE = 14


# CSV-Trennzeichen
CSV_DELIMITER = ";"


# Zeit zwischen Prüfungen, ob Datei vollständig kopiert wurde
WAIT_S = 0.5


# Maximale Wartezeit auf eine Datei
MAX_WAIT_S = 30


# Anzahl Move-Versuche
MOVE_RETRY = 10


# Pause zwischen Move-Versuchen
MOVE_RETRY_SLEEP = 0.3


# Unterstützte Bildformate
IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".tif",
    ".tiff",
    ".webp",
}


# =============================================================================
# KLASSEN-MAPPING LADEN
# =============================================================================

def load_class_mapping(
    path: Path
) -> Optional[Dict[int, str]]:

    """
    Lädt optional die Excel-Datei:

        C:/YOLO/Labels_mit_Nummern.xlsx

    Erwartet:
    - mindestens eine numerische Spalte
    - mindestens eine Textspalte

    Daraus wird:
        Klassen-ID -> Klassenname

    erstellt.
    """

    if not path.exists():

        print(
            f"⚠️ Klassen-Mapping nicht gefunden:\n"
            f"   {path}"
        )

        return None


    try:

        if path.suffix.lower() in {
            ".xlsx",
            ".xls"
        }:

            df = pd.read_excel(
                path,
                engine="openpyxl"
            )

        else:

            df = pd.read_csv(
                path,
                sep=None,
                engine="python"
            )


        numeric_columns = list(
            df.select_dtypes(
                include=[
                    "integer",
                    "floating"
                ]
            ).columns
        )


        text_columns = list(
            df.select_dtypes(
                include=[
                    "object",
                    "string"
                ]
            ).columns
        )


        if not numeric_columns:

            print(
                "⚠️ Keine numerische Klassen-ID "
                "in Mapping-Datei gefunden."
            )

            return None


        if not text_columns:

            print(
                "⚠️ Keine Textspalte mit "
                "Klassennamen gefunden."
            )

            return None


        id_column = numeric_columns[0]

        name_column = text_columns[0]


        mapping: Dict[int, str] = {}


        for _, row in df.iterrows():

            try:

                class_id = int(
                    row[id_column]
                )

                class_name = str(
                    row[name_column]
                ).strip()


                if (
                    class_name
                    and class_name.lower() != "nan"
                ):

                    mapping[class_id] = class_name


            except (
                ValueError,
                TypeError
            ):

                continue


        if not mapping:

            print(
                "⚠️ Mapping-Datei enthält "
                "keine verwendbaren Klassen."
            )

            return None


        print(
            f"✅ Klassen-Mapping geladen: "
            f"{len(mapping)} Klassen"
        )


        return mapping


    except Exception as exc:

        print(
            f"⚠️ Klassen-Mapping konnte "
            f"nicht geladen werden:"
        )

        print(
            f"   {type(exc).__name__}: "
            f"{exc}"
        )

        return None


# =============================================================================
# WATCHDOG HANDLER
# =============================================================================

class ImageHandler(
    FileSystemEventHandler
):

    def __init__(
        self,
        mapping: Optional[Dict[int, str]]
    ):

        super().__init__()


        # -------------------------------------------------------------
        # WICHTIG:
        # Beim Start existiert noch KEIN geladenes Modell.
        # -------------------------------------------------------------

        self.model = None


        self.mapping = mapping


        # Modell laden darf nicht gleichzeitig
        # von zwei Bildern ausgelöst werden.
        self.model_lock = threading.Lock()


        # Verarbeitung ebenfalls nacheinander
        self.processing_lock = threading.Lock()


        # Zuletzt bearbeitete Dateien
        # verhindert Doppel-Events durch Watchdog
        self.recent_files: Dict[str, float] = {}


    # =========================================================================
    # MODELL ERST BEI BEDARF LADEN
    # =========================================================================

    def _ensure_model_loaded(
        self
    ):

        """
        Lädt das Modell ausschließlich dann,
        wenn tatsächlich ein neues Bild verarbeitet wird.

        Beim ersten Bild:
            Modell laden

        Bei allen weiteren Bildern:
            bereits geladenes Modell verwenden
        """

        if self.model is not None:
            return


        with self.model_lock:

            # Noch einmal prüfen,
            # falls ein anderer Thread bereits geladen hat.
            if self.model is not None:
                return


            print()
            print("=" * 70)
            print("🧠 ERSTES NEUES BILD ERKANNT")
            print("=" * 70)

            print()
            print(
                "⏳ RF-DETR Modell wird jetzt einmalig geladen ..."
            )

            print(
                f"📦 Checkpoint:\n"
                f"   {MODEL_PATH}"
            )

            print(
                f"🧩 Patch Size: {PATCH_SIZE}"
            )


            if torch.cuda.is_available():

                print(
                    "🟢 CUDA verfügbar"
                )

                try:

                    print(
                        f"🎮 GPU: "
                        f"{torch.cuda.get_device_name(0)}"
                    )

                except Exception:

                    pass

            else:

                print(
                    "🟡 CUDA nicht verfügbar – "
                    "Inference läuft auf CPU."
                )


            try:

                # ---------------------------------------------------------
                # RF-DETR CHECKPOINT LADEN
                #
                # WICHTIG: RFDETRLargeDeprecated wird DIREKT instanziiert,
                # NICHT über RFDETRLargeDeprecated.from_checkpoint(...) oder
                # das generische RFDETR.from_checkpoint(...)!
                #
                # from_checkpoint(...) ist ein classmethod, das die
                # Modellklasse (hidden_dim/Encoder) IMMER selbst anhand der
                # Checkpoint-Metadaten (model_name / pretrain_weights /
                # Dateiname) neu errät – unabhängig davon, auf welcher
                # Klasse man from_checkpoint aufruft. Für diesen Checkpoint
                # (ohne passende Metadaten) errät es fälschlich das neue,
                # inkompatible RFDETRLarge (hidden_dim=256, kleinerer
                # Encoder) statt des alten Large-Modells, mit dem dieser
                # Checkpoint trainiert wurde (hidden_dim=384,
                # DINOv2-Base-Encoder) – das führt zu Size-Mismatch-Fehlern.
                #
                # Direktes Instanziieren von RFDETRLargeDeprecated(...)
                # erzwingt dagegen die korrekte Architektur (hidden_dim=384,
                # DINOv2-Base-Encoder, patch_size=14) und lädt die
                # Checkpoint-Gewichte über pretrain_weights=... . num_classes
                # wird dabei automatisch aus dem Checkpoint übernommen.
                #
                # trust_checkpoint=True:
                # nötig für den älteren vertrauenswürdigen Checkpoint
                # ---------------------------------------------------------

                self.model = RFDETRLargeDeprecated(
                    pretrain_weights=str(MODEL_PATH),
                    trust_checkpoint=True,
                    patch_size=PATCH_SIZE
                )


            except Exception as exc:

                self.model = None

                print()
                print(
                    "❌ MODELL KONNTE NICHT "
                    "GELADEN WERDEN"
                )

                print(
                    "-" * 70
                )

                print(
                    f"{type(exc).__name__}: "
                    f"{exc}"
                )

                print(
                    "-" * 70
                )

                raise


            print()
            print(
                "✅ RF-DETR Modell erfolgreich geladen."
            )

            print(
                "✅ Das Modell bleibt jetzt im Speicher."
            )

            print(
                "✅ Es wird für weitere Bilder "
                "NICHT erneut geladen."
            )

            print()


            # Klassen anzeigen
            try:

                class_names = list(
                    self.model.class_names
                )

                if class_names:

                    print(
                        f"🏷️ Modell enthält "
                        f"{len(class_names)} Klassen:"
                    )

                    for i, class_name in enumerate(
                        class_names
                    ):

                        print(
                            f"   {i}: {class_name}"
                        )

                    print()

            except Exception:

                pass


    # =========================================================================
    # PRÜFEN, OB DATEI IM ANALYZE-ORDNER LIEGT
    # =========================================================================

    @staticmethod
    def _is_in_analyze_folder(
        path: Path
    ) -> bool:

        try:

            return (
                path.parent.resolve()
                ==
                ANALYZE_FOLDER.resolve()
            )

        except Exception:

            return False


    # =========================================================================
    # DATEI VOLLSTÄNDIG KOPIERT?
    # =========================================================================

    @staticmethod
    def _wait_until_ready(
        path: Path
    ):

        """
        Wartet so lange, bis die Dateigröße stabil ist.

        Dadurch wird verhindert, dass ein Bild schon
        analysiert wird, während Windows es noch kopiert.
        """

        start_time = time.time()

        previous_size = -1

        stable_count = 0


        while True:

            try:

                if not path.exists():

                    raise FileNotFoundError(
                        path
                    )


                current_size = (
                    path.stat().st_size
                )


                if (
                    current_size > 0
                    and
                    current_size == previous_size
                ):

                    stable_count += 1

                else:

                    stable_count = 0


                previous_size = current_size


                # Zwei identische Größenprüfungen
                # hintereinander reichen.
                if stable_count >= 2:

                    # Testweise öffnen
                    with open(
                        path,
                        "rb"
                    ):

                        pass


                    # PIL zusätzlich prüfen
                    with Image.open(
                        path
                    ) as test_image:

                        test_image.verify()


                    return


            except (
                PermissionError,
                OSError
            ):

                pass


            if (
                time.time()
                -
                start_time
                >
                MAX_WAIT_S
            ):

                raise RuntimeError(
                    f"Timeout beim Warten auf "
                    f"{path.name}"
                )


            time.sleep(
                WAIT_S
            )


    # =========================================================================
    # EINDEUTIGEN DATEINAMEN ERZEUGEN
    # =========================================================================

    @staticmethod
    def _unique_path(
        folder: Path,
        filename: str
    ) -> Path:

        path = (
            folder
            /
            filename
        )


        counter = 1


        while path.exists():

            path = (
                folder
                /
                (
                    f"{Path(filename).stem}"
                    f"_{counter}"
                    f"{Path(filename).suffix}"
                )
            )

            counter += 1


        return path


    # =========================================================================
    # DATEI SICHER VERSCHIEBEN
    # =========================================================================

    @staticmethod
    def _safe_move(
        src: Path,
        dst: Path
    ):

        for _ in range(
            MOVE_RETRY
        ):

            try:

                shutil.move(
                    str(src),
                    str(dst)
                )

                return


            except PermissionError:

                time.sleep(
                    MOVE_RETRY_SLEEP
                )


        # Fallback
        shutil.copy2(
            str(src),
            str(dst)
        )

        src.unlink()


    # =========================================================================
    # KLASSENNAME ERMITTELN
    # =========================================================================

    def _get_class_name(
        self,
        class_id: int,
        predicted_name: Optional[str]
    ) -> str:

        """
        Priorität:

        1. Eigene Excel-Mapping-Datei
        2. Klassenname aus RF-DETR Prediction
        3. model.class_names
        4. class_ID
        """


        # -------------------------------------------------------------
        # 1. Excel-Mapping
        # -------------------------------------------------------------

        if (
            self.mapping
            and
            class_id in self.mapping
        ):

            return str(
                self.mapping[class_id]
            )


        # -------------------------------------------------------------
        # 2. Name direkt aus Prediction
        # -------------------------------------------------------------

        if predicted_name:

            clean_name = str(
                predicted_name
            ).strip()


            if (
                clean_name
                and
                clean_name.lower() != "nan"
                and
                clean_name != "__background__"
            ):

                return clean_name


        # -------------------------------------------------------------
        # 3. model.class_names
        # -------------------------------------------------------------

        try:

            class_names = list(
                self.model.class_names
            )


            if (
                0 <= class_id < len(
                    class_names
                )
            ):

                return str(
                    class_names[class_id]
                )


        except Exception:

            pass


        # -------------------------------------------------------------
        # 4. Fallback
        # -------------------------------------------------------------

        return (
            f"class_{class_id}"
        )


    # =========================================================================
    # DOPPELTE WATCHDOG EVENTS VERHINDERN
    # =========================================================================

    def _is_duplicate_event(
        self,
        path: Path
    ) -> bool:

        """
        Watchdog kann beim Kopieren gelegentlich
        mehrere Events erzeugen.

        Dasselbe Bild wird innerhalb von 5 Sekunden
        deshalb nur einmal angenommen.
        """

        now = time.time()

        key = str(
            path.resolve()
        ).lower()


        # Alte Einträge entfernen
        old_keys = [

            item

            for item, timestamp
            in self.recent_files.items()

            if (
                now
                -
                timestamp
                >
                30
            )
        ]


        for old_key in old_keys:

            self.recent_files.pop(
                old_key,
                None
            )


        last_time = (
            self.recent_files.get(
                key
            )
        )


        if (
            last_time is not None
            and
            now - last_time < 5
        ):

            return True


        self.recent_files[key] = now


        return False


    # =========================================================================
    # NEUE DATEI ERSTELLT
    # =========================================================================

    def on_created(
        self,
        event
    ):

        if event.is_directory:
            return


        path = Path(
            event.src_path
        )


        self._handle_event(
            path
        )


    # =========================================================================
    # DATEI IN DEN ORDNER VERSCHOBEN
    # =========================================================================

    def on_moved(
        self,
        event
    ):

        if event.is_directory:
            return


        path = Path(
            event.dest_path
        )


        self._handle_event(
            path
        )


    # =========================================================================
    # EVENT VERARBEITEN
    # =========================================================================

    def _handle_event(
        self,
        path: Path
    ):

        # Nur Dateien direkt im Analyze-Ordner
        if not self._is_in_analyze_folder(
            path
        ):

            return


        # Nur Bilder
        if (
            path.suffix.lower()
            not in
            IMAGE_EXTENSIONS
        ):

            return


        # Doppeltes Event ignorieren
        if self._is_duplicate_event(
            path
        ):

            return


        with self.processing_lock:

            try:

                print()
                print(
                    f"📥 Neues Bild erkannt: "
                    f"{path.name}"
                )


                # ---------------------------------------------------------
                # Warten, bis Datei vollständig kopiert ist
                # ---------------------------------------------------------

                self._wait_until_ready(
                    path
                )


                # ---------------------------------------------------------
                # MODELL JETZT ERST LADEN
                #
                # Beim ersten Bild wird es geladen.
                # Danach wird sofort das vorhandene Modell verwendet.
                # ---------------------------------------------------------

                self._ensure_model_loaded()


                # ---------------------------------------------------------
                # Bild analysieren
                # ---------------------------------------------------------

                self.process(
                    path
                )


            except Exception as exc:

                print()
                print(
                    f"❌ FEHLER bei "
                    f"{path.name}"
                )

                print(
                    f"   {type(exc).__name__}: "
                    f"{exc}"
                )

                print()


    # =========================================================================
    # BILD ANALYSIEREN
    # =========================================================================

    def process(
        self,
        img_path: Path
    ):

        print()
        print(
            "=" * 70
        )

        print(
            f"🔎 ANALYSE: "
            f"{img_path.name}"
        )

        print(
            "=" * 70
        )


        start_time = time.time()


        # ---------------------------------------------------------------------
        # ORIGINALBILD ÖFFNEN
        # ---------------------------------------------------------------------

        with Image.open(
            img_path
        ) as original:

            original_format = (
                original.format
            )

            image = original.convert(
                "RGB"
            )


        # ---------------------------------------------------------------------
        # RF-DETR INFERENCE
        # ---------------------------------------------------------------------

        print(
            f"🎯 Inference mit "
            f"Confidence >= "
            f"{CONFIDENCE:.0%} ..."
        )


        detections = (
            self.model.predict(
                image,
                threshold=CONFIDENCE,
                include_source_image=False
            )
        )


        # ---------------------------------------------------------------------
        # DATEN AUS DETECTIONS
        # ---------------------------------------------------------------------

        boxes = (
            detections.xyxy
        )


        class_ids = (
            detections.class_id
        )


        confidences = (
            detections.confidence
        )


        predicted_names = None


        try:

            predicted_names = (
                detections.data.get(
                    "class_name"
                )
            )

        except Exception:

            predicted_names = None


        # ---------------------------------------------------------------------
        # ZÄHLER
        # ---------------------------------------------------------------------

        counts: Dict[str, int] = {}


        # Vorab alle Excel-Klassen mit 0 anlegen
        if self.mapping:

            for name in (
                self.mapping.values()
            ):

                counts[
                    str(name)
                ] = 0


        # Alternativ Klassen aus Modell
        else:

            try:

                for name in (
                    self.model.class_names
                ):

                    clean_name = str(
                        name
                    )


                    if (
                        clean_name
                        !=
                        "__background__"
                    ):

                        counts[
                            clean_name
                        ] = 0


            except Exception:

                pass


        # ---------------------------------------------------------------------
        # BILD FÜR ANNOTATION
        # ---------------------------------------------------------------------

        annotated = (
            image.copy()
        )


        draw = ImageDraw.Draw(
            annotated
        )


        try:

            font = ImageFont.truetype(
                "arial.ttf",
                size=18
            )

        except Exception:

            font = ImageFont.load_default()


        number_of_detections = (
            len(detections)
        )


        print()
        print(
            f"📦 Gefundene Objekte: "
            f"{number_of_detections}"
        )


        if (
            number_of_detections == 0
        ):

            print(
                "ℹ️ Keine Objekte über "
                "dem Confidence-Schwellwert."
            )


        print()


        # ---------------------------------------------------------------------
        # JEDE ERKENNUNG DURCHGEHEN
        # ---------------------------------------------------------------------

        for index in range(
            number_of_detections
        ):

            # -----------------------------------------------------------------
            # Klassen-ID
            # -----------------------------------------------------------------

            if class_ids is not None:

                class_id = int(
                    class_ids[index]
                )

            else:

                class_id = -1


            # -----------------------------------------------------------------
            # Confidence
            # -----------------------------------------------------------------

            if confidences is not None:

                confidence = float(
                    confidences[index]
                )

            else:

                confidence = 0.0


            # -----------------------------------------------------------------
            # Klassenname aus Prediction
            # -----------------------------------------------------------------

            predicted_name = None


            if (
                predicted_names
                is not None
            ):

                try:

                    predicted_name = str(
                        predicted_names[index]
                    )

                except Exception:

                    predicted_name = None


            class_name = (
                self._get_class_name(
                    class_id,
                    predicted_name
                )
            )


            # -----------------------------------------------------------------
            # ZÄHLEN
            # -----------------------------------------------------------------

            if (
                class_name
                not in
                counts
            ):

                counts[
                    class_name
                ] = 0


            counts[
                class_name
            ] += 1


            # -----------------------------------------------------------------
            # BOUNDING BOX
            # -----------------------------------------------------------------

            box = (
                boxes[index]
            )


            x1 = int(
                round(
                    float(
                        box[0]
                    )
                )
            )

            y1 = int(
                round(
                    float(
                        box[1]
                    )
                )
            )

            x2 = int(
                round(
                    float(
                        box[2]
                    )
                )
            )

            y2 = int(
                round(
                    float(
                        box[3]
                    )
                )
            )


            # Bildgrenzen absichern
            x1 = max(
                0,
                min(
                    x1,
                    annotated.width - 1
                )
            )

            y1 = max(
                0,
                min(
                    y1,
                    annotated.height - 1
                )
            )

            x2 = max(
                0,
                min(
                    x2,
                    annotated.width - 1
                )
            )

            y2 = max(
                0,
                min(
                    y2,
                    annotated.height - 1
                )
            )


            # -----------------------------------------------------------------
            # ROTE BOUNDING BOX
            # -----------------------------------------------------------------

            draw.rectangle(
                [
                    x1,
                    y1,
                    x2,
                    y2
                ],
                outline=(
                    255,
                    0,
                    0
                ),
                width=4
            )


            # -----------------------------------------------------------------
            # LABEL
            # -----------------------------------------------------------------

            label = (
                f"{class_name} "
                f"{confidence:.1%}"
            )


            try:

                text_bbox = (
                    draw.textbbox(
                        (
                            x1,
                            y1
                        ),
                        label,
                        font=font
                    )
                )


                text_width = (
                    text_bbox[2]
                    -
                    text_bbox[0]
                )


                text_height = (
                    text_bbox[3]
                    -
                    text_bbox[1]
                )


            except Exception:

                text_width = (
                    max(
                        80,
                        len(label) * 8
                    )
                )

                text_height = 18


            label_y = max(
                0,
                y1
                -
                text_height
                -
                10
            )


            # Schwarzer Hintergrund
            draw.rectangle(
                [
                    x1,
                    label_y,
                    x1
                    +
                    text_width
                    +
                    10,
                    label_y
                    +
                    text_height
                    +
                    10
                ],
                fill=(
                    0,
                    0,
                    0
                )
            )


            # Weißer Text
            draw.text(
                (
                    x1 + 5,
                    label_y + 5
                ),
                label,
                fill=(
                    255,
                    255,
                    255
                ),
                font=font
            )


            print(
                f"   ✔ "
                f"{class_name:<35} "
                f"{confidence:>7.1%}"
            )


        # ---------------------------------------------------------------------
        # RESULT-BILD SPEICHERN
        # ---------------------------------------------------------------------

        result_image_path = (
            self._unique_path(
                RESULT_FOLDER,
                (
                    f"{img_path.stem}"
                    f"_result"
                    f"{img_path.suffix}"
                )
            )
        )


        try:

            if (
                original_format
                is not None
            ):

                annotated.save(
                    result_image_path,
                    format=original_format
                )

            else:

                annotated.save(
                    result_image_path
                )


        except Exception:

            # Fallback auf JPEG
            result_image_path = (
                self._unique_path(
                    RESULT_FOLDER,
                    (
                        f"{img_path.stem}"
                        f"_result.jpg"
                    )
                )
            )


            annotated.save(
                result_image_path,
                format="JPEG",
                quality=95
            )


        annotated.close()

        image.close()


        # ---------------------------------------------------------------------
        # CSV MIT KLASSENZÄHLUNG
        # ---------------------------------------------------------------------

        result_csv_path = (
            self._unique_path(
                RESULT_FOLDER,
                (
                    f"{img_path.stem}"
                    f"_counts.csv"
                )
            )
        )


        with open(
            result_csv_path,
            "w",
            newline="",
            encoding="utf-8-sig"
        ) as csv_file:

            writer = csv.writer(
                csv_file,
                delimiter=CSV_DELIMITER
            )


            writer.writerow(
                [
                    "class",
                    "count"
                ]
            )


            for (
                class_name,
                count
            ) in counts.items():

                writer.writerow(
                    [
                        class_name,
                        count
                    ]
                )


        # ---------------------------------------------------------------------
        # ZUSÄTZLICHE DETAIL-CSV
        # ---------------------------------------------------------------------

        detail_csv_path = (
            self._unique_path(
                RESULT_FOLDER,
                (
                    f"{img_path.stem}"
                    f"_details.csv"
                )
            )
        )


        with open(
            detail_csv_path,
            "w",
            newline="",
            encoding="utf-8-sig"
        ) as csv_file:

            writer = csv.writer(
                csv_file,
                delimiter=CSV_DELIMITER
            )


            writer.writerow(
                [
                    "object",
                    "class_id",
                    "class",
                    "confidence",
                    "x1",
                    "y1",
                    "x2",
                    "y2"
                ]
            )


            for index in range(
                number_of_detections
            ):

                if class_ids is not None:

                    class_id = int(
                        class_ids[index]
                    )

                else:

                    class_id = -1


                if confidences is not None:

                    confidence = float(
                        confidences[index]
                    )

                else:

                    confidence = 0.0


                predicted_name = None


                if (
                    predicted_names
                    is not None
                ):

                    try:

                        predicted_name = str(
                            predicted_names[index]
                        )

                    except Exception:

                        predicted_name = None


                class_name = (
                    self._get_class_name(
                        class_id,
                        predicted_name
                    )
                )


                box = (
                    boxes[index]
                )


                writer.writerow(
                    [
                        index + 1,
                        class_id,
                        class_name,
                        f"{confidence:.6f}",
                        float(box[0]),
                        float(box[1]),
                        float(box[2]),
                        float(box[3])
                    ]
                )


        # ---------------------------------------------------------------------
        # ORIGINALBILD NACH DONE
        # ---------------------------------------------------------------------

        done_path = (
            self._unique_path(
                DONE_FOLDER,
                img_path.name
            )
        )


        self._safe_move(
            img_path,
            done_path
        )


        # ---------------------------------------------------------------------
        # SPEICHER AUFRÄUMEN
        # ---------------------------------------------------------------------

        del detections

        gc.collect()


        # ---------------------------------------------------------------------
        # FERTIG
        # ---------------------------------------------------------------------

        elapsed = (
            time.time()
            -
            start_time
        )


        total_objects = sum(
            counts.values()
        )


        print()
        print(
            "=" * 70
        )

        print(
            "✅ ANALYSE ABGESCHLOSSEN"
        )

        print(
            "=" * 70
        )

        print(
            f"📷 Bild: "
            f"{img_path.name}"
        )

        print(
            f"🎯 Erkannte Objekte: "
            f"{total_objects}"
        )

        print(
            f"⏱️ Dauer: "
            f"{elapsed:.2f} Sekunden"
        )

        print()
        print(
            f"🖼️ Ergebnisbild:\n"
            f"   {result_image_path}"
        )

        print()
        print(
            f"📊 Klassen-CSV:\n"
            f"   {result_csv_path}"
        )

        print()
        print(
            f"📋 Detail-CSV:\n"
            f"   {detail_csv_path}"
        )

        print()
        print(
            f"📁 Original verschoben nach:\n"
            f"   {done_path}"
        )

        print()
        print(
            "🟢 Watcher wartet wieder "
            "auf das nächste neue Bild ..."
        )

        print(
            "=" * 70
        )

        print()


# =============================================================================
# MAIN
# =============================================================================

if __name__ == "__main__":

    print()
    print(
        "=" * 70
    )

    print(
        "🚀 RF-DETR IMAGE WATCHER"
    )

    print(
        "=" * 70
    )

    print()


    # -------------------------------------------------------------------------
    # ORDNER ERSTELLEN
    # -------------------------------------------------------------------------

    for folder in (
        ANALYZE_FOLDER,
        RESULT_FOLDER,
        DONE_FOLDER
    ):

        folder.mkdir(
            parents=True,
            exist_ok=True
        )


    # -------------------------------------------------------------------------
    # MODELLDATEI PRÜFEN
    #
    # Nur prüfen – NICHT laden!
    # -------------------------------------------------------------------------

    if not MODEL_PATH.exists():

        raise FileNotFoundError(
            f"RF-DETR Checkpoint nicht gefunden:\n"
            f"{MODEL_PATH}"
        )


    print(
        "✅ Checkpoint gefunden:"
    )

    print(
        f"   {MODEL_PATH}"
    )

    print()


    # -------------------------------------------------------------------------
    # MAPPING LADEN
    #
    # Nur Excel-Datei – das KI-Modell wird noch NICHT geladen.
    # -------------------------------------------------------------------------

    mapping = (
        load_class_mapping(
            CLASS_MAP_PATH
        )
    )


    # -------------------------------------------------------------------------
    # HANDLER
    # -------------------------------------------------------------------------

    handler = ImageHandler(
        mapping=mapping
    )


    # -------------------------------------------------------------------------
    # WICHTIG:
    #
    # ES GIBT HIER ABSICHTLICH KEINEN AUFRUF VON:
    #
    # process_existing_images(...)
    #
    # Dadurch werden Bilder, die beim Programmstart bereits in Analyze
    # liegen, NICHT verarbeitet.
    # -------------------------------------------------------------------------


    # -------------------------------------------------------------------------
    # WATCHDOG STARTEN
    # -------------------------------------------------------------------------

    observer = Observer()


    observer.schedule(
        handler,
        str(ANALYZE_FOLDER),
        recursive=False
    )


    observer.start()


    print()
    print(
        "=" * 70
    )

    print(
        "🟢 WATCHER AKTIV"
    )

    print(
        "=" * 70
    )

    print()

    print(
        "📂 Überwachter Ordner:"
    )

    print(
        f"   {ANALYZE_FOLDER}"
    )

    print()

    print(
        "✅ Das RF-DETR-Modell wurde "
        "NOCH NICHT geladen."
    )

    print()

    print(
        "➡️ Lege jetzt ein NEUES Foto "
        "in den Analyze-Ordner."
    )

    print()

    print(
        "➡️ Erst dann wird das Modell "
        "beim ersten Mal geladen."
    )

    print()

    print(
        "➡️ Danach bleibt das Modell "
        "im Speicher und wird wiederverwendet."
    )

    print()

    print(
        "➡️ Bereits vorhandene Bilder "
        "werden ignoriert."
    )

    print()

    print(
        "➡️ Beenden mit STRG + C"
    )

    print()

    print(
        "=" * 70
    )

    print()


    # -------------------------------------------------------------------------
    # WATCHER DAUERHAFT LAUFEN LASSEN
    # -------------------------------------------------------------------------

    try:

        while True:

            time.sleep(
                1
            )


    except KeyboardInterrupt:

        print()

        print(
            "🛑 Watcher wird beendet ..."
        )

        observer.stop()


    finally:

        observer.join()


    print()

    print(
        "✅ RF-DETR Image Watcher beendet."
    )
