from PySide6.QtWidgets import QApplication, QLabel
from PySide6.QtCore import QSettings
from .qt_view import AtherialPage

app = QApplication([])
app.setOrganizationName("BrokenYellowProductions")
app.setApplicationName("Atherium")
page = AtherialPage(QLabel("Embed your Intelligence builder here."), QSettings())
page.resize(1100, 800)
page.choose_view(1)
page.show()
app.exec()
