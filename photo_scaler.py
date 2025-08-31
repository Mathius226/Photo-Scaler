import os
from qgis.PyQt.QtCore import Qt, QPointF
from qgis.PyQt.QtWidgets import (QDockWidget, QFileDialog, QInputDialog,
                                 QMessageBox, QColorDialog)
from qgis.PyQt.QtGui import QColor, QPainter, QPen
from qgis.core import (QgsApplication, QgsPlugin, QgsRasterLayer, QgsProject,
                       QgsPointXY, QgsUnitTypes, QgsDistanceArea)
from qgis.gui import QgsMapTool, QgsMapCanvas, QgsMapCanvasAbstractPainter

# Importar los archivos UI y resources generados
# Asegúrate de que estos archivos se generen antes de ejecutar el plugin
from .resources import *
from .photo_scaler_dialog_base import Ui_PhotoScalerDockWidgetBase

class PhotoScalerPainter(QgsMapCanvasAbstractPainter):
    """
    Custom painter to draw persistent measurements on the canvas.
    """
    def __init__(self, canvas: QgsMapCanvas, measurements: list, reference_points: list, reference_pixel_dist: float, line_color: QColor, line_opacity: int, current_units: str, scale_factor: float):
        super().__init__(canvas)
        self.canvas = canvas
        self.measurements = measurements
        self.reference_points = reference_points
        self.reference_pixel_dist = reference_pixel_dist
        self.line_color = line_color
        self.line_opacity = line_opacity
        self.current_units = current_units
        self.scale_factor = scale_factor
        self.meters_to_feet = 3.28084 # 1 meter = 3.28084 feet

    def doRender(self, painter: QPainter, transform: QgsCoordinateTransform):
        """
        Draws the reference and measurement lines/labels on the canvas.
        """
        painter.setRenderHint(QPainter.Antialiasing)

        # Set pen style based on plugin settings
        pen_color = QColor(self.line_color)
        pen_color.setAlpha(self.line_opacity)
        pen = QPen(pen_color, 2, Qt.SolidLine)
        painter.setPen(pen)

        # Draw Reference Line
        if len(self.reference_points) == 2:
            p1_pixel = self.toCanvasCoordinates(self.reference_points[0])
            p2_pixel = self.toCanvasCoordinates(self.reference_points[1])
            painter.drawLine(p1_pixel, p2_pixel)
            # Optional: Add a label for the reference value if needed, but often not necessary.
            # text_pos = (p1_pixel + p2_pixel) / 2 # Simplified midpoint
            # painter.drawText(text_pos, f"{self.reference_value:.2f} {self.current_units}")


        # Draw Measurement Lines and Labels
        for meas in self.measurements:
            p1_pixel = self.toCanvasCoordinates(meas['p1'])
            p2_pixel = self.toCanvasCoordinates(meas['p2'])
            calculated_dist_meters = meas['distance_meters'] # Always stored in meters

            # Convert distance for display based on current units
            if self.current_units == 'Meters (m)':
                 display_dist = calculated_dist_meters
                 unit_suffix = ' m'
            else: # Feet (ft)
                 display_dist = calculated_dist_meters * self.meters_to_feet
                 unit_suffix = ' ft'

            painter.drawLine(p1_pixel, p2_pixel)

            # Draw text label
            # Position the text near the midpoint
            text_pos = QPointF((p1_pixel.x() + p2_pixel.x()) / 2, (p1_pixel.y() + p2_pixel.y()) / 2)
            # Offset text slightly to avoid overlapping the line
            offset_x = 10
            offset_y = -10
            painter.drawText(text_pos + QPointF(offset_x, offset_y), f"{display_dist:.2f}{unit_suffix}")


    def toCanvasCoordinates(self, point: QgsPointXY) -> QPointF:
        """Converts layer point coordinates to canvas pixel coordinates."""
        transform = self.canvas.getCoordinateTransform()
        # Note: For images added without georeferencing, layer coordinates *are* pixel coordinates relative to top-left (0,0)
        # The canvas transform handles conversion from layer coordinates to screen pixels.
        # We assume the loaded image layer's extent matches its pixel dimensions (0,0) to (width, height).
        return transform.transform(point)


class PhotoScalerMapTool(QgsMapTool):
    """Base Map Tool for Photo Scaler actions."""
    def __init__(self, canvas: QgsMapCanvas):
        QgsMapTool.__init__(self, canvas)
        self.canvas = canvas
        self.points = []
        self.callback = None # Function to call after two points are selected

    def canvasPressEvent(self, event):
        """Handle mouse clicks on the canvas."""
        if event.button() == Qt.LeftButton:
            # Capture canvas coordinates (which correspond to layer/pixel coords for the image)
            clicked_point = self.canvasToLayerCoordinates(event.pos())
            self.points.append(clicked_point)

            # Trigger callback after the second click
            if len(self.points) == 2:
                if self.callback:
                    self.callback(self.points[0], self.points[1])
                self.reset() # Reset for the next measurement

    def reset(self):
        """Resets the tool state."""
        self.points = []
        # You might want to switch back to the pan tool or similar after measurement
        # QgsApplication.instance().mapCanvas().setMapTool(QgsMapToolPan(self.canvas))


class PhotoScalerReferenceTool(PhotoScalerMapTool):
    """Map Tool specifically for selecting reference points."""
    def __init__(self, canvas: QgsMapCanvas, parent_plugin):
        super().__init__(canvas)
        self.parent_plugin = parent_plugin
        self.callback = self.parent_plugin.handle_reference_points

class PhotoScalerMeasureTool(PhotoScalerMapTool):
    """Map Tool specifically for selecting measurement points."""
    def __init__(self, canvas: QgsMapCanvas, parent_plugin):
        super().__init__(canvas)
        self.parent_plugin = parent_plugin
        self.callback = self.parent_plugin.handle_measurement_points


class PhotoScaler(QgsPlugin):

    def __init__(self, iface):
        """Constructor."""
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)

        # References to GUI and other objects
        self.dockwidget = None
        self.tool_bar = None
        self.menu = None
        self.actions = []

        # Plugin state variables
        self.image_layer = None
        self.reference_points = [] # [point1, point2]
        self.reference_real_distance = None # Value in meters
        self.scale_factor = None # real_distance (m) / pixel_distance
        self.measurements = [] # List of {'p1': point1, 'p2': point2, 'distance_meters': value}

        self.current_unit = 'Meters (m)' # Default unit
        self.line_color = QColor(255, 0, 0) # Default color (Red)
        self.line_opacity = 150 # Default opacity (0-255)

        # Custom map tools
        self.reference_tool = None
        self.measure_tool = None

        # Custom painter for drawing on canvas
        self.canvas_painter = None


    def initGui(self):
        """Create the plugin's GUI components."""
        self.dockwidget = QDockWidget("Photo Scaler")
        self.ui = Ui_PhotoScalerDockWidgetBase()
        self.ui.setupUi(self.dockwidget)

        # --- Connect Signals ---
        self.ui.pushButtonLoadImage.clicked.connect(self.load_image)
        self.ui.pushButtonSetReference.clicked.connect(self.activate_reference_tool)
        self.ui.pushButtonMeasure.clicked.connect(self.activate_measure_tool)
        self.ui.comboBoxUnits.currentTextChanged.connect(self.change_units)
        self.ui.pushButtonColor.clicked.connect(self.select_line_color)
        self.ui.sliderTransparency.valueChanged.connect(self.change_line_transparency)

        # Set initial color button background
        self.update_color_button_icon()

        # --- Add DockWidget to QGIS ---
        self.iface.addDockWidget(Qt.RightDockWidgetArea, self.dockwidget)

        # --- Create and Add Actions/Toolbars (Optional but standard) ---
        # action = QAction("Photo Scaler", self.iface.mainWindow())
        # action.triggered.connect(self.show_dockwidget)
        # self.iface.addPluginToMenu("&Photo Scaler", action)
        # self.tool_bar = self.iface.addToolBar("Photo Scaler")
        # self.tool_bar.addAction(action)
        # self.actions.append(action)

        # --- Initialize Map Tools ---
        self.reference_tool = PhotoScalerReferenceTool(self.iface.mapCanvas(), self)
        self.measure_tool = PhotoScalerMeasureTool(self.iface.mapCanvas(), self)

        # --- Initialize Custom Painter ---
        self.canvas_painter = PhotoScalerPainter(
            self.iface.mapCanvas(),
            self.measurements,
            self.reference_points,
            None, # Pixel dist not needed by painter directly
            self.line_color,
            self.line_opacity,
            self.current_unit,
            None # Scale factor not needed by painter directly
        )
        self.iface.mapCanvas().addTypePainter(self.canvas_painter)
        self.iface.mapCanvas().refreshDrawing.connect(self.update_painter_data) # Connect to repaint on refresh

        # --- Update Painter Data Initially ---
        self.update_painter_data() # Ensure painter has initial state

        # --- Update GUI State Initially ---
        self.update_gui_state()


    def unload(self):
        """Removes the plugin's GUI components."""
        if self.dockwidget:
            self.iface.removeDockWidget(self.dockwidget)

        # if self.tool_bar:
        #     del self.tool_bar
        # for action in self.actions:
        #     self.iface.removePluginMenu("&Photo Scaler", action)
        #     self.iface.removeToolBarIcon(action)
        #     del action
        # self.actions = []

        # Deactivate custom tools if active
        if self.iface.mapCanvas().mapTool() in [self.reference_tool, self.measure_tool]:
             self.iface.mapCanvas().unsetMapTool(QgsMapTool(self.iface.mapCanvas())) # Go back to default tool

        # Remove map tools (optional, garbage collection handles this often)
        self.reference_tool = None
        self.measure_tool = None

        # Remove the custom painter
        if self.canvas_painter:
             self.iface.mapCanvas().removeTypePainter(self.canvas_painter)
             self.iface.mapCanvas().refreshDrawing.disconnect(self.update_painter_data)
             self.canvas_painter = None

        # Remove loaded image layer if any (optional)
        if self.image_layer and self.image_layer.isValid():
             QgsProject.instance().removeMapLayer(self.image_layer.id())
             self.image_layer = None

        # Clear stored measurements and reference
        self.measurements = []
        self.reference_points = []
        self.reference_real_distance = None
        self.scale_factor = None


    # --- UI Interaction Handlers ---

    def load_image(self):
        """Opens a file dialog and loads the selected image as a raster layer."""
        file_dialog = QFileDialog()
        file_path, _ = file_dialog.getOpenFileName(
            self.dockwidget,
            "Select Image File",
            "",
            "Image Files (*.jpg *.png *.tif *.tiff)" # Filter common image formats
        )

        if file_path:
            # Remove previous image layer if exists
            if self.image_layer and self.image_layer.isValid():
                 QgsProject.instance().removeMapLayer(self.image_layer.id())
                 self.image_layer = None
                 self.measurements = [] # Clear measurements from previous image
                 self.reference_points = [] # Clear reference from previous image
                 self.reference_real_distance = None
                 self.scale_factor = None

            # Load the new image as a raster layer
            # QGIS treats simple images as raster layers with pixel coordinates
            layer = QgsRasterLayer(file_path, os.path.basename(file_path))

            if not layer.isValid():
                QMessageBox.critical(self.dockwidget, "Error", "Could not load image file.")
                self.image_layer = None # Ensure it's None on failure
            else:
                QgsProject.instance().addMapLayer(layer)
                self.image_layer = layer
                self.iface.mapCanvas().setExtent(layer.extent()) # Zoom to the image extent
                self.iface.mapCanvas().refresh()

            self.update_gui_state()
            self.update_painter_data() # Clear old drawings


    def activate_reference_tool(self):
        """Activates the map tool for setting the reference distance."""
        if not self.image_layer or not self.image_layer.isValid():
            QMessageBox.warning(self.dockwidget, "Warning", "Please load an image first.")
            return

        self.reference_points = [] # Reset reference points
        self.reference_real_distance = None
        self.scale_factor = None
        self.ui.labelStatus.setText("Define reference: Click 1st point...")
        self.iface.mapCanvas().setMapTool(self.reference_tool)
        self.update_gui_state()
        self.update_painter_data() # Clear old drawings


    def activate_measure_tool(self):
        """Activates the map tool for measuring distances."""
        if not self.image_layer or not self.image_layer.isValid():
            QMessageBox.warning(self.dockwidget, "Warning", "Please load an image first.")
            return
        if self.scale_factor is None:
            QMessageBox.warning(self.dockwidget, "Warning", "Please define the reference distance first.")
            return

        self.ui.labelStatus.setText("Measure: Click 1st point...")
        self.iface.mapCanvas().setMapTool(self.measure_tool)
        self.update_gui_state()

    def handle_reference_points(self, p1: QgsPointXY, p2: QgsPointXY):
        """Called by ReferencePointsTool after two points are selected."""
        self.reference_points = [p1, p2]

        # Calculate pixel distance between points
        pixel_distance = QgsDistanceArea()
        # For unreferenced rasters, the distance in the layer's CRS (unknown) corresponds to pixel distance.
        # Use Haversine method with Ellipsoid 'None' for planar distance in layer units (pixels).
        # Ensure QGIS is configured with a default planar measurement method or set one explicitly if needed.
        # A simpler approach is to calculate the Euclidean distance directly from QgsPointXY
        pixel_dist = ((p2.x() - p1.x())**2 + (p2.y() - p1.y())**2)**0.5

        if pixel_dist == 0:
             QMessageBox.warning(self.dockwidget, "Warning", "Reference points are too close.")
             self.reference_points = []
             self.ui.labelStatus.setText("Define reference failed. Try again.")
             self.iface.mapCanvas().unsetMapTool(QgsMapTool(self.iface.mapCanvas()))
             self.update_gui_state()
             self.update_painter_data()
             return

        # Ask user for the real distance value
        real_dist_str, ok = QInputDialog.getDouble(
            self.dockwidget,
            "Define Reference Distance",
            f"Enter the real distance between the two points (in meters by default):",
            decimals=3,
            value=1.0 # Default value
        )

        if ok:
            self.reference_real_distance = real_dist_str # Store in meters internally
            self.scale_factor = self.reference_real_distance / pixel_dist
            self.ui.labelStatus.setText(f"Reference set. Scale Factor: {self.scale_factor:.4f} m/px")
            # Switch back to Pan tool after setting reference
            self.iface.mapCanvas().unsetMapTool(QgsMapTool(self.iface.mapCanvas()))
            self.update_gui_state()
            self.update_painter_data() # Redraw to show reference line
        else:
            # User cancelled
            self.reference_points = []
            self.reference_real_distance = None
            self.scale_factor = None
            self.ui.labelStatus.setText("Define reference cancelled.")
            self.iface.mapCanvas().unsetMapTool(QgsMapTool(self.iface.mapCanvas()))
            self.update_gui_state()
            self.update_painter_data()

    def handle_measurement_points(self, p1: QgsPointXY, p2: QgsPointXY):
        """Called by MeasurePointsTool after two points are selected."""
        if self.scale_factor is None:
            QMessageBox.warning(self.dockwidget, "Warning", "Reference distance not set.")
            self.ui.labelStatus.setText("Measure failed: Reference not set.")
            self.iface.mapCanvas().unsetMapTool(QgsMapTool(self.iface.mapCanvas()))
            self.update_gui_state()
            return

        # Calculate pixel distance
        pixel_dist = ((p2.x() - p1.x())**2 + (p2.y() - p1.y())**2)**0.5

        # Calculate real distance (stored in meters)
        real_dist_meters = pixel_dist * self.scale_factor

        # Store the measurement
        self.measurements.append({
            'p1': p1,
            'p2': p2,
            'distance_meters': real_dist_meters,
            'color': self.line_color, # Store current style with measurement
            'opacity': self.line_opacity
        })

        # Update status text (optional, maybe better just draw on canvas)
        # self.ui.labelStatus.setText(f"Last measured: {real_dist_meters:.2f} m")

        # Switch back to Pan tool after measurement
        self.iface.mapCanvas().unsetMapTool(QgsMapTool(self.iface.mapCanvas()))
        self.update_gui_state()
        self.iface.mapCanvas().refresh() # Trigger repaint to show the new measurement


    # --- Style and Units Handlers ---

    def change_units(self, unit_text: str):
        """Updates the unit displayed for measurements."""
        self.current_unit = unit_text
        self.ui.labelStatus.setText(f"Units set to {self.current_unit}")
        self.iface.mapCanvas().refresh() # Trigger repaint to show updated labels
        self.update_painter_data() # Ensure painter has the new unit

    def select_line_color(self):
        """Opens a color dialog to select the line color."""
        color = QColorDialog.getColor(self.line_color, self.dockwidget, "Select Line Color")
        if color.isValid():
            self.line_color = color
            self.update_color_button_icon()
            # Update existing measurements' color (optional, or apply only to new?)
            # For this version, let's make it apply to ALL drawings instantly
            # for meas in self.measurements:
            #     meas['color'] = self.line_color # Apply to stored data if we want measurements to remember their original color
            self.iface.mapCanvas().refresh()
            self.update_painter_data() # Ensure painter has the new color

    def change_line_transparency(self, value: int):
        """Updates the line transparency based on slider value (0-255)."""
        self.line_opacity = value
        # Apply to existing measurements' opacity (optional, or apply only to new?)
        # for meas in self.measurements:
        #     meas['opacity'] = self.line_opacity # Apply to stored data if we want measurements to remember their original opacity
        self.iface.mapCanvas().refresh()
        self.update_painter_data() # Ensure painter has the new opacity

    def update_color_button_icon(self):
         """Updates the background color of the color button."""
         pixmap = QPixmap(20, 20)
         pixmap.fill(self.line_color)
         self.ui.pushButtonColor.setIcon(QIcon(pixmap))

    # --- State Management ---

    def update_gui_state(self):
        """Updates GUI elements based on current plugin state (e.g., enable/disable buttons)."""
        image_loaded = self.image_layer is not None and self.image_layer.isValid()
        reference_set = self.scale_factor is not None

        self.ui.pushButtonSetReference.setEnabled(image_loaded)
        self.ui.pushButtonMeasure.setEnabled(image_loaded and reference_set)
        # Disable map tools buttons if map tool is active (visually indicates which tool is on)
        current_tool = self.iface.mapCanvas().mapTool()
        self.ui.pushButtonSetReference.setChecked(current_tool == self.reference_tool)
        self.ui.pushButtonMeasure.setChecked(current_tool == self.measure_tool)
        # Allow changing units and style regardless of state
        self.ui.comboBoxUnits.setEnabled(True)
        self.ui.pushButtonColor.setEnabled(True)
        self.ui.sliderTransparency.setEnabled(True)

        # Update status label based on state
        if not image_loaded:
            self.ui.labelStatus.setText("Load an image to start.")
        elif not reference_set:
            self.ui.labelStatus.setText("Image loaded. Define reference.")
        else:
             display_dist_ref = self.reference_real_distance
             if self.current_unit == 'Feet (ft)':
                  display_dist_ref *= self.canvas_painter.meters_to_feet # Reuse the conversion factor from painter
             unit_suffix = ' m' if self.current_unit == 'Meters (m)' else ' ft'
             status_text = f"Reference set ({display_dist_ref:.2f}{unit_suffix}). Ready to measure."
             if len(self.measurements) > 0:
                  last_meas = self.measurements[-1]['distance_meters']
                  if self.current_unit == 'Feet (ft)':
                       last_meas *= self.canvas_painter.meters_to_feet
                  status_text += f"\nLast measured: {last_meas:.2f}{unit_suffix}"
             self.ui.labelStatus.setText(status_text)

    def update_painter_data(self):
        """Updates the painter with the current data before a repaint."""
        if self.canvas_painter:
            self.canvas_painter.measurements = self.measurements
            self.canvas_painter.reference_points = self.reference_points
            # Pixel dist reference is not really used by the painter, but keep it updated if needed
            self.canvas_painter.line_color = self.line_color
            self.canvas_painter.line_opacity = self.line_opacity
            self.canvas_painter.current_units = self.current_unit
            self.canvas_painter.scale_factor = self.scale_factor # Ensure scale factor is passed

        # No need to refresh canvas here, this is called *before* refreshDrawing