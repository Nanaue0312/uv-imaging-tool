#pragma once

#include <QApplication>
#include <QString>
#include <QWidget>

namespace uv::ui {

inline constexpr int kControlHeight = 28;

QString app_stylesheet();
void apply_theme(QApplication& app);
void apply_theme(QWidget* widget);

void set_widget_property(QWidget* widget, const char* name, const QVariant& value);
void set_label_role(QWidget* label, const char* role);
void set_button_role(QWidget* button, const char* role);

}  // namespace uv::ui
