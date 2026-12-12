plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.elliot.b525mobile"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.elliot.b525mobile"
        minSdk = 26
        targetSdk = 35
        versionCode = 10
        versionName = "1.0.9"

        ndk {
            abiFilters += listOf("arm64-v8a")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPython("C:/Users/ELLIOT/AppData/Local/Programs/Python/Python313/python.exe")
        pip {
            install("requests")
        }
    }
}

afterEvaluate {
    tasks.named("assembleDebug") {
        doLast {
            val apkDir = layout.buildDirectory.dir("outputs/apk/debug").get().asFile
            val source = apkDir.resolve("app-debug.apk")
            if (source.isFile) {
                val target = apkDir.resolve("B525-Mobile.apk")
                source.copyTo(target, overwrite = true)
                println("B525 Mobile APK: $target")
            }
        }
    }
}
