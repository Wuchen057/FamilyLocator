plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.family.locator"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.family.locator"
        minSdk = 26
        targetSdk = 34
        versionCode = 4
        versionName = "2.3.1"
    }

    buildFeatures {
        buildConfig = true
    }

    signingConfigs {
        val storeFilePath = System.getenv("SIGNING_STORE_FILE")
        val storePwd = System.getenv("SIGNING_STORE_PASSWORD")
        val keyAliasName = System.getenv("SIGNING_KEY_ALIAS")
        val keyPwd = System.getenv("SIGNING_KEY_PASSWORD")
        if (!storeFilePath.isNullOrBlank() &&
            !storePwd.isNullOrBlank() &&
            !keyAliasName.isNullOrBlank() &&
            !keyPwd.isNullOrBlank() &&
            file(storeFilePath).exists()
        ) {
            create("release") {
                storeFile = file(storeFilePath)
                storePassword = storePwd
                keyAlias = keyAliasName
                keyPassword = keyPwd
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            val releaseSigning = signingConfigs.findByName("release")
            if (releaseSigning != null) {
                signingConfig = releaseSigning
            }
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("com.google.android.material:material:1.12.0")
    implementation("androidx.constraintlayout:constraintlayout:2.1.4")
}
