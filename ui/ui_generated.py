# -*- coding: utf-8 -*-
#
# 本文件由 tools/regen_ui.py 生成：内部调用 pyside6-uic，再精简掉未使用的导入。
# 修改界面请改 PicSense.ui（Designer），然后执行：
#     python tools/regen_ui.py
# 直接改本文件会在下次生成时被覆盖。

################################################################################
## Form generated from reading UI file 'PicSense.ui'
##
## Created by: Qt User Interface Compiler version 6.11.0
##
## WARNING! All changes made in this file will be lost when recompiling UI file!
################################################################################

from PySide6.QtCore import QCoreApplication, QMetaObject, QRect, QSize, Qt
from PySide6.QtGui import QAction, QFont
from PySide6.QtWidgets import (QComboBox, QFormLayout, QFrame, QGraphicsView, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMenu, QMenuBar, QProgressBar,
    QPushButton, QSpinBox, QStackedWidget, QStatusBar, QVBoxLayout, QWidget)


class Ui_MainWindow(object):
    def setupUi(self, MainWindow):
        if not MainWindow.objectName():
            MainWindow.setObjectName(u"MainWindow")
        MainWindow.resize(700, 500)
        MainWindow.setMinimumSize(QSize(700, 500))
        self.action_edit_config = QAction(MainWindow)
        self.action_edit_config.setObjectName(u"action_edit_config")
        self.action_save_config = QAction(MainWindow)
        self.action_save_config.setObjectName(u"action_save_config")
        self.action_load_config = QAction(MainWindow)
        self.action_load_config.setObjectName(u"action_load_config")
        self.magin_tool = QAction(MainWindow)
        self.magin_tool.setObjectName(u"magin_tool")
        self.action_chinese = QAction(MainWindow)
        self.action_chinese.setObjectName(u"action_chinese")
        self.action_english = QAction(MainWindow)
        self.action_english.setObjectName(u"action_english")
        self.action_instruction = QAction(MainWindow)
        self.action_instruction.setObjectName(u"action_instruction")
        self.action_about = QAction(MainWindow)
        self.action_about.setObjectName(u"action_about")
        self.action_update = QAction(MainWindow)
        self.action_update.setObjectName(u"action_update")
        self.action_view_log = QAction(MainWindow)
        self.action_view_log.setObjectName(u"action_view_log")
        self.centralwidget = QWidget(MainWindow)
        self.centralwidget.setObjectName(u"centralwidget")
        self.gridLayout_2 = QGridLayout(self.centralwidget)
        self.gridLayout_2.setObjectName(u"gridLayout_2")
        self.gridLayout_2.setContentsMargins(-1, 0, -1, -1)
        self.widget_2 = QWidget(self.centralwidget)
        self.widget_2.setObjectName(u"widget_2")
        self.horizontalLayout = QHBoxLayout(self.widget_2)
        self.horizontalLayout.setSpacing(0)
        self.horizontalLayout.setObjectName(u"horizontalLayout")
        self.horizontalLayout.setContentsMargins(0, 0, 0, 0)
        self.widget_show_list = QWidget(self.widget_2)
        self.widget_show_list.setObjectName(u"widget_show_list")
        self.verticalLayout_2 = QVBoxLayout(self.widget_show_list)
        self.verticalLayout_2.setObjectName(u"verticalLayout_2")
        self.pushButton_choose_json = QPushButton(self.widget_show_list)
        self.pushButton_choose_json.setObjectName(u"pushButton_choose_json")

        self.verticalLayout_2.addWidget(self.pushButton_choose_json)

        self.listWidget = QListWidget(self.widget_show_list)
        self.listWidget.setObjectName(u"listWidget")

        self.verticalLayout_2.addWidget(self.listWidget)


        self.horizontalLayout.addWidget(self.widget_show_list)

        self.widget_date_edit = QWidget(self.widget_2)
        self.widget_date_edit.setObjectName(u"widget_date_edit")
        self.formLayout = QFormLayout(self.widget_date_edit)
        self.formLayout.setObjectName(u"formLayout")
        self.label_year = QLabel(self.widget_date_edit)
        self.label_year.setObjectName(u"label_year")

        self.formLayout.setWidget(0, QFormLayout.ItemRole.LabelRole, self.label_year)

        self.spinBox_year = QSpinBox(self.widget_date_edit)
        self.spinBox_year.setObjectName(u"spinBox_year")
        self.spinBox_year.setMaximum(9999999)

        self.formLayout.setWidget(0, QFormLayout.ItemRole.FieldRole, self.spinBox_year)

        self.label_month = QLabel(self.widget_date_edit)
        self.label_month.setObjectName(u"label_month")

        self.formLayout.setWidget(1, QFormLayout.ItemRole.LabelRole, self.label_month)

        self.spinBox_month = QSpinBox(self.widget_date_edit)
        self.spinBox_month.setObjectName(u"spinBox_month")
        self.spinBox_month.setMaximum(12)

        self.formLayout.setWidget(1, QFormLayout.ItemRole.FieldRole, self.spinBox_month)

        self.label_day = QLabel(self.widget_date_edit)
        self.label_day.setObjectName(u"label_day")

        self.formLayout.setWidget(2, QFormLayout.ItemRole.LabelRole, self.label_day)

        self.spinBox_day = QSpinBox(self.widget_date_edit)
        self.spinBox_day.setObjectName(u"spinBox_day")
        self.spinBox_day.setMaximum(31)

        self.formLayout.setWidget(2, QFormLayout.ItemRole.FieldRole, self.spinBox_day)

        self.label_hour = QLabel(self.widget_date_edit)
        self.label_hour.setObjectName(u"label_hour")

        self.formLayout.setWidget(3, QFormLayout.ItemRole.LabelRole, self.label_hour)

        self.spinBox_hour = QSpinBox(self.widget_date_edit)
        self.spinBox_hour.setObjectName(u"spinBox_hour")
        self.spinBox_hour.setMaximum(24)

        self.formLayout.setWidget(3, QFormLayout.ItemRole.FieldRole, self.spinBox_hour)

        self.label_minute = QLabel(self.widget_date_edit)
        self.label_minute.setObjectName(u"label_minute")

        self.formLayout.setWidget(4, QFormLayout.ItemRole.LabelRole, self.label_minute)

        self.spinBox_minute = QSpinBox(self.widget_date_edit)
        self.spinBox_minute.setObjectName(u"spinBox_minute")
        self.spinBox_minute.setMaximum(59)

        self.formLayout.setWidget(4, QFormLayout.ItemRole.FieldRole, self.spinBox_minute)

        self.label_second = QLabel(self.widget_date_edit)
        self.label_second.setObjectName(u"label_second")

        self.formLayout.setWidget(5, QFormLayout.ItemRole.LabelRole, self.label_second)

        self.spinBox_second = QSpinBox(self.widget_date_edit)
        self.spinBox_second.setObjectName(u"spinBox_second")
        self.spinBox_second.setMaximum(59)

        self.formLayout.setWidget(5, QFormLayout.ItemRole.FieldRole, self.spinBox_second)

        self.pushButton_modify_exif = QPushButton(self.widget_date_edit)
        self.pushButton_modify_exif.setObjectName(u"pushButton_modify_exif")

        self.formLayout.setWidget(6, QFormLayout.ItemRole.SpanningRole, self.pushButton_modify_exif)

        self.pushButton_modify_greatname = QPushButton(self.widget_date_edit)
        self.pushButton_modify_greatname.setObjectName(u"pushButton_modify_greatname")

        self.formLayout.setWidget(7, QFormLayout.ItemRole.SpanningRole, self.pushButton_modify_greatname)


        self.horizontalLayout.addWidget(self.widget_date_edit)

        self.stackedWidget_reshow = QStackedWidget(self.widget_2)
        self.stackedWidget_reshow.setObjectName(u"stackedWidget_reshow")
        self.page_pic = QWidget()
        self.page_pic.setObjectName(u"page_pic")
        self.gridLayout_3 = QGridLayout(self.page_pic)
        self.gridLayout_3.setObjectName(u"gridLayout_3")
        self.graphicsView_pic = QGraphicsView(self.page_pic)
        self.graphicsView_pic.setObjectName(u"graphicsView_pic")

        self.gridLayout_3.addWidget(self.graphicsView_pic, 0, 0, 1, 1)

        self.stackedWidget_reshow.addWidget(self.page_pic)
        self.page_video = QWidget()
        self.page_video.setObjectName(u"page_video")
        self.gridLayout_4 = QGridLayout(self.page_video)
        self.gridLayout_4.setObjectName(u"gridLayout_4")
        self.graphicsView_video = QGraphicsView(self.page_video)
        self.graphicsView_video.setObjectName(u"graphicsView_video")

        self.gridLayout_4.addWidget(self.graphicsView_video, 0, 0, 1, 1)

        self.stackedWidget_reshow.addWidget(self.page_video)

        self.horizontalLayout.addWidget(self.stackedWidget_reshow)

        self.horizontalLayout.setStretch(0, 3)
        self.horizontalLayout.setStretch(1, 2)
        self.horizontalLayout.setStretch(2, 5)

        self.gridLayout_2.addWidget(self.widget_2, 5, 0, 1, 3)

        self.frame = QFrame(self.centralwidget)
        self.frame.setObjectName(u"frame")
        self.frame.setInputMethodHints(Qt.InputMethodHint.ImhNone)
        self.frame.setFrameShape(QFrame.Shape.StyledPanel)
        self.frame.setFrameShadow(QFrame.Shadow.Raised)
        self.verticalLayout = QVBoxLayout(self.frame)
        self.verticalLayout.setSpacing(0)
        self.verticalLayout.setObjectName(u"verticalLayout")
        self.verticalLayout.setContentsMargins(0, 0, 0, 0)
        self.label_progressBar = QLabel(self.frame)
        self.label_progressBar.setObjectName(u"label_progressBar")
        self.label_progressBar.setAutoFillBackground(False)
        self.label_progressBar.setInputMethodHints(Qt.InputMethodHint.ImhNone)
        self.label_progressBar.setFrameShape(QFrame.Shape.NoFrame)
        self.label_progressBar.setFrameShadow(QFrame.Shadow.Plain)
        self.label_progressBar.setTextFormat(Qt.TextFormat.AutoText)
        self.label_progressBar.setScaledContents(False)
        self.label_progressBar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label_progressBar.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)

        self.verticalLayout.addWidget(self.label_progressBar)

        self.progressBar = QProgressBar(self.frame)
        self.progressBar.setObjectName(u"progressBar")
        self.progressBar.setMinimumSize(QSize(0, 35))
        self.progressBar.setSizeIncrement(QSize(0, 0))
        self.progressBar.setBaseSize(QSize(0, 0))
        font = QFont()
        font.setFamilies([u"Microsoft YaHei UI"])
        font.setPointSize(9)
        font.setKerning(True)
        self.progressBar.setFont(font)
        self.progressBar.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)
        self.progressBar.setAcceptDrops(False)
        self.progressBar.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.progressBar.setAutoFillBackground(False)
        self.progressBar.setStyleSheet(u"QProgressBar {\n"
"        border: 2px solid #999999;\n"
"        border-radius: 5px;\n"
"        text-align: center;\n"
"        background-color: #e0e0e0;\n"
"    }\n"
"    QProgressBar::chunk {\n"
"        background-color: #4a9eff;\n"
"        border-radius: 3px;\n"
"    }")
        self.progressBar.setValue(0)
        self.progressBar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progressBar.setTextDirection(QProgressBar.Direction.TopToBottom)

        self.verticalLayout.addWidget(self.progressBar)


        self.gridLayout_2.addWidget(self.frame, 3, 1, 1, 2)

        self.pushButton_choose_input = QPushButton(self.centralwidget)
        self.pushButton_choose_input.setObjectName(u"pushButton_choose_input")

        self.gridLayout_2.addWidget(self.pushButton_choose_input, 0, 2, 1, 1)

        self.label_input = QLabel(self.centralwidget)
        self.label_input.setObjectName(u"label_input")

        self.gridLayout_2.addWidget(self.label_input, 0, 0, 1, 1)

        self.lineEdit_input = QLineEdit(self.centralwidget)
        self.lineEdit_input.setObjectName(u"lineEdit_input")

        self.gridLayout_2.addWidget(self.lineEdit_input, 0, 1, 1, 1)

        self.widget_file_ops_mode = QWidget(self.centralwidget)
        self.widget_file_ops_mode.setObjectName(u"widget_file_ops_mode")
        self.gridLayout = QGridLayout(self.widget_file_ops_mode)
        self.gridLayout.setSpacing(0)
        self.gridLayout.setObjectName(u"gridLayout")
        self.gridLayout.setContentsMargins(0, 0, 0, 0)
        self.comboBox_mode = QComboBox(self.widget_file_ops_mode)
        self.comboBox_mode.addItem("")
        self.comboBox_mode.addItem("")
        self.comboBox_mode.addItem("")
        self.comboBox_mode.setObjectName(u"comboBox_mode")

        self.gridLayout.addWidget(self.comboBox_mode, 0, 1, 1, 1)

        self.pushButton_do_file = QPushButton(self.widget_file_ops_mode)
        self.pushButton_do_file.setObjectName(u"pushButton_do_file")

        self.gridLayout.addWidget(self.pushButton_do_file, 1, 3, 1, 2)

        self.label_same_name = QLabel(self.widget_file_ops_mode)
        self.label_same_name.setObjectName(u"label_same_name")
        self.label_same_name.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.gridLayout.addWidget(self.label_same_name, 0, 3, 1, 1)

        self.pushButton_choose_dependent = QPushButton(self.widget_file_ops_mode)
        self.pushButton_choose_dependent.setObjectName(u"pushButton_choose_dependent")

        self.gridLayout.addWidget(self.pushButton_choose_dependent, 1, 0, 1, 2)

        self.comboBox_same_name_mode = QComboBox(self.widget_file_ops_mode)
        self.comboBox_same_name_mode.addItem("")
        self.comboBox_same_name_mode.addItem("")
        self.comboBox_same_name_mode.addItem("")
        self.comboBox_same_name_mode.setObjectName(u"comboBox_same_name_mode")

        self.gridLayout.addWidget(self.comboBox_same_name_mode, 0, 4, 1, 1)

        self.label_operate_mode = QLabel(self.widget_file_ops_mode)
        self.label_operate_mode.setObjectName(u"label_operate_mode")
        self.label_operate_mode.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.gridLayout.addWidget(self.label_operate_mode, 0, 0, 1, 1)


        self.gridLayout_2.addWidget(self.widget_file_ops_mode, 4, 0, 1, 3)

        self.lineEdit_output = QLineEdit(self.centralwidget)
        self.lineEdit_output.setObjectName(u"lineEdit_output")

        self.gridLayout_2.addWidget(self.lineEdit_output, 1, 1, 1, 1)

        self.pushButton_choose_output = QPushButton(self.centralwidget)
        self.pushButton_choose_output.setObjectName(u"pushButton_choose_output")

        self.gridLayout_2.addWidget(self.pushButton_choose_output, 1, 2, 1, 1)

        self.label_output = QLabel(self.centralwidget)
        self.label_output.setObjectName(u"label_output")

        self.gridLayout_2.addWidget(self.label_output, 1, 0, 1, 1)

        self.pushButton_run = QPushButton(self.centralwidget)
        self.pushButton_run.setObjectName(u"pushButton_run")
        self.pushButton_run.setMinimumSize(QSize(0, 40))

        self.gridLayout_2.addWidget(self.pushButton_run, 3, 0, 1, 1)

        MainWindow.setCentralWidget(self.centralwidget)
        self.menubar = QMenuBar(MainWindow)
        self.menubar.setObjectName(u"menubar")
        self.menubar.setGeometry(QRect(0, 0, 700, 33))
        self.menu_config = QMenu(self.menubar)
        self.menu_config.setObjectName(u"menu_config")
        self.menu_view = QMenu(self.menubar)
        self.menu_view.setObjectName(u"menu_view")
        self.menu_language = QMenu(self.menubar)
        self.menu_language.setObjectName(u"menu_language")
        self.menu_help = QMenu(self.menubar)
        self.menu_help.setObjectName(u"menu_help")
        self.menu_view_analysis_report = QMenu(self.menubar)
        self.menu_view_analysis_report.setObjectName(u"menu_view_analysis_report")
        self.menu_view_regular_expression = QMenu(self.menubar)
        self.menu_view_regular_expression.setObjectName(u"menu_view_regular_expression")
        self.menu_quit = QMenu(self.menubar)
        self.menu_quit.setObjectName(u"menu_quit")
        MainWindow.setMenuBar(self.menubar)
        self.statusbar = QStatusBar(MainWindow)
        self.statusbar.setObjectName(u"statusbar")
        MainWindow.setStatusBar(self.statusbar)

        self.menubar.addAction(self.menu_config.menuAction())
        self.menubar.addAction(self.menu_view.menuAction())
        self.menubar.addAction(self.menu_language.menuAction())
        self.menubar.addAction(self.menu_help.menuAction())
        self.menubar.addAction(self.menu_view_analysis_report.menuAction())
        self.menubar.addAction(self.menu_view_regular_expression.menuAction())
        self.menubar.addAction(self.menu_quit.menuAction())
        self.menu_config.addAction(self.action_edit_config)
        self.menu_config.addAction(self.action_load_config)
        self.menu_config.addAction(self.action_save_config)
        self.menu_config.addSeparator()
        self.menu_config.addAction(self.magin_tool)
        self.menu_view.addAction(self.action_view_log)
        self.menu_language.addAction(self.action_chinese)
        self.menu_language.addAction(self.action_english)
        self.menu_help.addAction(self.action_instruction)
        self.menu_help.addAction(self.action_about)
        self.menu_help.addAction(self.action_update)

        self.retranslateUi(MainWindow)

        self.stackedWidget_reshow.setCurrentIndex(0)


        QMetaObject.connectSlotsByName(MainWindow)
    # setupUi

    def retranslateUi(self, MainWindow):
        MainWindow.setWindowTitle(QCoreApplication.translate("MainWindow", u"MainWindow", None))
        self.action_edit_config.setText(QCoreApplication.translate("MainWindow", u"\u914d\u7f6e\u7f16\u8f91\u5668", None))
        self.action_save_config.setText(QCoreApplication.translate("MainWindow", u"\u4fdd\u5b58\u914d\u7f6e", None))
        self.action_load_config.setText(QCoreApplication.translate("MainWindow", u"\u52a0\u8f7d\u914d\u7f6e", None))
        self.magin_tool.setText(QCoreApplication.translate("MainWindow", u"\u9b54\u672f\u5de5\u5177", None))
        self.action_chinese.setText(QCoreApplication.translate("MainWindow", u"\u4e2d\u6587", None))
        self.action_chinese.setIconText(QCoreApplication.translate("MainWindow", u"\u4e2d\u6587", None))
        self.action_english.setText(QCoreApplication.translate("MainWindow", u"English", None))
        self.action_instruction.setText(QCoreApplication.translate("MainWindow", u"\u4f7f\u7528\u8bf4\u660e", None))
        self.action_about.setText(QCoreApplication.translate("MainWindow", u"\u5173\u4e8e", None))
        self.action_update.setText(QCoreApplication.translate("MainWindow", u"\u68c0\u67e5\u66f4\u65b0", None))
        self.action_view_log.setText(QCoreApplication.translate("MainWindow", u"\u663e\u793a\u65e5\u5fd7", None))
        self.pushButton_choose_json.setText(QCoreApplication.translate("MainWindow", u"\u9009\u62e9\u9519\u8bef\u5217\u8868", None))
        self.label_year.setText(QCoreApplication.translate("MainWindow", u"\u5e74", None))
        self.label_month.setText(QCoreApplication.translate("MainWindow", u"\u6708", None))
        self.label_day.setText(QCoreApplication.translate("MainWindow", u"\u65e5", None))
        self.label_hour.setText(QCoreApplication.translate("MainWindow", u"\u65f6", None))
        self.label_minute.setText(QCoreApplication.translate("MainWindow", u"\u5206", None))
        self.label_second.setText(QCoreApplication.translate("MainWindow", u"\u79d2", None))
        self.pushButton_modify_exif.setText(QCoreApplication.translate("MainWindow", u"\u4fee\u6539EXIF", None))
        self.pushButton_modify_greatname.setText(QCoreApplication.translate("MainWindow", u"\u4fee\u6539\u6587\u4ef6\u540d", None))
        self.label_progressBar.setText(QCoreApplication.translate("MainWindow", u"\u72b6\u6001", None))
        self.progressBar.setFormat(QCoreApplication.translate("MainWindow", u"%p%", None))
        self.pushButton_choose_input.setText(QCoreApplication.translate("MainWindow", u"\u6d4f\u89c8", None))
        self.label_input.setText(QCoreApplication.translate("MainWindow", u"\u8f93\u5165\u6587\u4ef6\u5939", None))
        self.comboBox_mode.setItemText(0, QCoreApplication.translate("MainWindow", u"\u94fe\u63a5", None))
        self.comboBox_mode.setItemText(1, QCoreApplication.translate("MainWindow", u"\u590d\u5236", None))
        self.comboBox_mode.setItemText(2, QCoreApplication.translate("MainWindow", u"\u79fb\u52a8", None))

        self.pushButton_do_file.setText(QCoreApplication.translate("MainWindow", u"\u6267\u884c\u6587\u4ef6\u64cd\u4f5c", None))
        self.label_same_name.setText(QCoreApplication.translate("MainWindow", u"\u540c\u540d\u6587\u4ef6\u64cd\u4f5c", None))
        self.pushButton_choose_dependent.setText(QCoreApplication.translate("MainWindow", u"\u9009\u62e9\u4f9d\u8d56\u6587\u4ef6", None))
        self.comboBox_same_name_mode.setItemText(0, QCoreApplication.translate("MainWindow", u"\u8df3\u8fc7", None))
        self.comboBox_same_name_mode.setItemText(1, QCoreApplication.translate("MainWindow", u"\u8986\u76d6", None))
        self.comboBox_same_name_mode.setItemText(2, QCoreApplication.translate("MainWindow", u"\u91cd\u547d\u540d", None))

        self.label_operate_mode.setText(QCoreApplication.translate("MainWindow", u"\u64cd\u4f5c\u7c7b\u578b", None))
        self.pushButton_choose_output.setText(QCoreApplication.translate("MainWindow", u"\u6d4f\u89c8", None))
        self.label_output.setText(QCoreApplication.translate("MainWindow", u"\u8f93\u51fa\u6587\u4ef6\u5939", None))
        self.pushButton_run.setText(QCoreApplication.translate("MainWindow", u"\u5206\u6790\u5a92\u4f53\u6587\u4ef6", None))
        self.menu_config.setTitle(QCoreApplication.translate("MainWindow", u"\u914d\u7f6e", None))
        self.menu_view.setTitle(QCoreApplication.translate("MainWindow", u"\u89c6\u56fe", None))
        self.menu_language.setTitle(QCoreApplication.translate("MainWindow", u"\u8bed\u8a00", None))
        self.menu_help.setTitle(QCoreApplication.translate("MainWindow", u"\u5e2e\u52a9", None))
        self.menu_view_analysis_report.setTitle(QCoreApplication.translate("MainWindow", u"\u67e5\u770b\u5206\u6790\u62a5\u544a", None))
        self.menu_view_regular_expression.setTitle(QCoreApplication.translate("MainWindow", u"\u67e5\u770b\u6b63\u5219\u8868\u8fbe\u5f0f\u5065\u5eb7\u5ea6", None))
        self.menu_quit.setTitle(QCoreApplication.translate("MainWindow", u"\u9000\u51fa", None))
    # retranslateUi

