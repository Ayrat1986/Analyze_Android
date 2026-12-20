// File: app/build.gradle.kts
// Version: v1.1
// Date: 2026-12-20

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.ayrat.chessanalytics"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.ayrat.chessanalytics"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"

        ndk {
            abiFilters += listOf("arm64-v8a")
        }
    }

    buildTypes {
        release {
            isDebuggable = false
            isMinifyEnabled = false
            // TODO: при необходимости включить ProGuard/R8 для уменьшения поверхности атаки
        }
        debug {
            isDebuggable = true
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }

    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }
}

chaquopy {
    defaultConfig {
        version = "3.11"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.webkit:webkit:1.11.0")

    // Шифрованное хранилище секретов (Android Keystore).
    // Проверенная версия на момент правки; при обновлении — перепроверить release notes.
    implementation("androidx.security:security-crypto:1.1.0-alpha06")
}
