/*
    SPDX-License-Identifier: LGPL-2.1-only OR LGPL-3.0-only OR LicenseRef-KDE-Accepted-LGPL
    SPDX-FileCopyrightText: 2025 GlobalProtect VPN Plugin
*/

#include "gpclientwidget.h"
#include "ui_gpclientwidget.h"

// The MTU and field rules (plain C, shared with the GTK editors)
#include "nm-gpclient-mtu.h"
#include "nm-gpclient-validate.h"

// plasma-nm's own password field with the storage menu (bundled header)
#include "passwordfield.h"

#include <KLocalizedString>
#include <NetworkManagerQt/Utils>
#include <QAction>
#include <QCheckBox>
#include <QComboBox>
#include <QFileDialog>
#include <QFileInfo>
#include <QIcon>
#include <QLineEdit>
#include <QSignalBlocker>
#include <QStyle>
#include <QDoubleSpinBox>
#include <QString>
#include <QStringList>

/* First entry of the preferred-gateway combo: let the portal decide. Stored as
 * no vpn.data value at all, so existing profiles keep behaving the same. */
static QString gatewayAutoLabel()
{
    return i18n("First proposed by portal (automatic)");
}

/* A "choose a file" icon in a path field: the chosen file goes into the field
 * (typing still works). The dialog starts in the folder of the current path. */
static void addChooseFileAction(QLineEdit *edit, QWidget *parent, const QString &title)
{
    auto *action = new QAction(QIcon::fromTheme(QStringLiteral("document-open"), edit->style()->standardIcon(QStyle::SP_DialogOpenButton)),
                               i18n("Choose a file"), edit);
    action->setToolTip(i18n("Choose a file"));
    edit->addAction(action, QLineEdit::TrailingPosition);
    QObject::connect(action, &QAction::triggered, edit, [edit, parent, title]() {
        const QString current = edit->text().trimmed();
        const QString startDir = QFileInfo(current).isAbsolute() ? QFileInfo(current).absolutePath() : QString();
        const QString path = QFileDialog::getOpenFileName(parent, title, startDir);
        if (!path.isEmpty()) {
            edit->setText(path);
        }
    });
}

/* Last entry of the browser combo: the user types the path of a browser. */
static QString customBrowserLabel()
{
    return i18n("Custom...");
}

/* The browser to store: empty for the "Custom..." entry itself. In another
 * language that label is not a valid browser name ("Własna..."), so it must not
 * reach the validator either. */
static QString browserValue(const QString &text)
{
    const QString browser = text.trimmed();
    return browser == customBrowserLabel() ? QString() : browser;
}

/* NetworkManager stops a VPN activation after vpn.timeout seconds (0 = its
 * default, usually 60 s), which is too short for a SAML login with MFA. A new
 * connection with browser authentication starts with this value (issue #46).
 * It is longer than the limit of the browser login itself (GP_AUTH_TIMEOUT,
 * 300 s, scripts/browser-wrapper.sh) plus the time to connect after the login,
 * so that limit and its clearer error come first. */
static const int samlTimeoutDefault = 360;

/* The storage menu of a PasswordField, as NMSettingSecretFlags: 1 = agent-owned
 * (this user only), 0 = system-owned (all users, in the profile), 2 = not saved
 * (asked every time). A new connection starts with the agent. The index is the
 * position in these arrays (the same mapping as plasma-nm's openconnect and
 * l2tp plugins). */
static const uint passwordFlagsByIndex[] = {1, 0, 2};
static const PasswordField::PasswordOption passwordOptionByIndex[] = {
    PasswordField::StoreForUser,
    PasswordField::StoreForAllUsers,
    PasswordField::AlwaysAsk,
};

static int storageIndex(const PasswordField *field)
{
    switch (field->passwordOption()) {
    case PasswordField::StoreForAllUsers:
        return 1;
    case PasswordField::AlwaysAsk:
        return 2;
    default:
        return 0;
    }
}

static void setupPasswordField(PasswordField *field)
{
    field->setPasswordModeEnabled(true);
    field->setPasswordOptionsEnabled(true);
}

/* Browser values understood by the service (see resolve_browser()) */
static const QStringList browserValues = {
    QStringLiteral("edge"),
    QStringLiteral("firefox"),
    QStringLiteral("chrome"),
    QStringLiteral("chromium"),
    QStringLiteral("default"),
};

static const QStringList osValues = {
    QStringLiteral("Linux"),
    QStringLiteral("Windows"),
    QStringLiteral("Mac"),
};

GpclientWidget::GpclientWidget(const NetworkManager::VpnSetting::Ptr &setting, QWidget *parent)
    : SettingWidget(setting, parent)
    , m_ui(new Ui::GpclientWidget)
{
    m_ui->setupUi(this);

    m_ui->browserComboBox->addItems(browserValues);
    m_ui->browserComboBox->addItem(customBrowserLabel());

    m_ui->osComboBox->addItem(i18n("Automatic"), QString());
    const QStringList osLabels = {
        i18n("Linux"),
        i18n("Windows"),
        i18n("Mac"),
    };
    for (int i = 0; i < osValues.size(); i++) {
        m_ui->osComboBox->addItem(osLabels.at(i), osValues.at(i));
    }

    m_ui->authModeComboBox->addItem(i18n("Browser (SAML, passkey, 2FA)"));
    m_ui->authModeComboBox->addItem(i18n("Username and password (RSA token)"));

    m_ui->preferredGatewayComboBox->addItem(gatewayAutoLabel());

    setupPasswordField(m_ui->passwordField);
    setupPasswordField(m_ui->certPassField);

    m_ui->fixOpensslComboBox->addItem(i18n("Automatic (enable when the portal needs it)"));
    m_ui->fixOpensslComboBox->addItem(i18n("Always on"));
    m_ui->fixOpensslComboBox->addItem(i18n("Never"));

    m_ui->samlAuthComboBox->addItem(i18n("In the service (default)"));
    m_ui->samlAuthComboBox->addItem(i18n("In the login dialog"));

    // vpn.timeout is a guint32, so the field is a QDoubleSpinBox without decimals
    // (a QSpinBox stops at INT_MAX).

    // Load configuration if available
    loadConfig(setting);

    // Connect signals for change notification
    connect(m_ui->gatewayLineEdit, &QLineEdit::textChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->asGatewayCheckBox, &QCheckBox::toggled, this, &GpclientWidget::settingChanged);
    connect(m_ui->nmRoutingCheckBox, &QCheckBox::toggled, this, &GpclientWidget::settingChanged);
    connect(m_ui->preferredGatewayComboBox, &QComboBox::currentTextChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->authModeComboBox, &QComboBox::currentTextChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->authModeComboBox, QOverload<int>::of(&QComboBox::currentIndexChanged), this, [this](int index) {
        // The password is used only by "Username and password"
        setPasswordVisible(index == 1);
        if (m_timeoutFollowsAuthMode) {
            // Keep following: only the user's own choice stops it
            const QSignalBlocker blocker(m_ui->timeoutSpinBox);
            m_ui->timeoutSpinBox->setValue(index == 0 ? static_cast<double>(samlTimeoutDefault) : 0.0);
        }
    });
    connect(m_ui->timeoutSpinBox, QOverload<double>::of(&QDoubleSpinBox::valueChanged), this, [this]() {
        // The user chose a value: keep it whatever the authentication mode.
        m_timeoutFollowsAuthMode = false;
        // plasma-nm 5 watches only QSpinBox in watchChangedSetting(), so a
        // QDoubleSpinBox needs our own emit there (checked by the timeout test).
        // plasma-nm 6 also watches QDoubleSpinBox, so there settingChanged comes
        // twice, which is harmless.
        Q_EMIT settingChanged();
    });
    connect(m_ui->mtuSpinBox, QOverload<int>::of(&QSpinBox::valueChanged), this, [this]() {
        // loadConfig() blocks this signal while it sets the value
        m_mtuTouched = true;
        Q_EMIT settingChanged();
    });
    connect(m_ui->usernameLineEdit, &QLineEdit::textChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->passwordField, &PasswordField::textChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->passwordField, &PasswordField::passwordOptionChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->browserComboBox, &QComboBox::currentTextChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->osComboBox, QOverload<int>::of(&QComboBox::currentIndexChanged), this, &GpclientWidget::settingChanged);
    connect(m_ui->dnsLineEdit, &QLineEdit::textChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->userCertLineEdit, &QLineEdit::textChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->userKeyLineEdit, &QLineEdit::textChanged, this, &GpclientWidget::settingChanged);
    addChooseFileAction(m_ui->userCertLineEdit, this, i18n("Choose the client certificate"));
    addChooseFileAction(m_ui->userKeyLineEdit, this, i18n("Choose the private key"));
    addChooseFileAction(m_ui->hipScriptLineEdit, this, i18n("Choose the HIP script"));
    connect(m_ui->certPassField, &PasswordField::textChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->certPassField, &PasswordField::passwordOptionChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->hipCheckBox, &QCheckBox::toggled, this, &GpclientWidget::settingChanged);
    connect(m_ui->hipScriptLineEdit, &QLineEdit::textChanged, this, &GpclientWidget::settingChanged);
    // The HIP script only matters while HIP is on
    connect(m_ui->hipCheckBox, &QCheckBox::toggled, m_ui->hipScriptLabel, &QWidget::setEnabled);
    connect(m_ui->hipCheckBox, &QCheckBox::toggled, m_ui->hipScriptLineEdit, &QWidget::setEnabled);
    connect(m_ui->fixOpensslComboBox, &QComboBox::currentTextChanged, this, &GpclientWidget::settingChanged);
    connect(m_ui->samlAuthComboBox, &QComboBox::currentTextChanged, this, &GpclientWidget::settingChanged);

    auto update_valid = [this]() {
        Q_EMIT validChanged(isValid());
    };
    connect(m_ui->gatewayLineEdit, &QLineEdit::textChanged, this, update_valid);
    connect(m_ui->usernameLineEdit, &QLineEdit::textChanged, this, update_valid);
    connect(m_ui->browserComboBox, &QComboBox::currentTextChanged, this, update_valid);
    connect(m_ui->osComboBox, QOverload<int>::of(&QComboBox::currentIndexChanged), this, update_valid);
    connect(m_ui->dnsLineEdit, &QLineEdit::textChanged, this, update_valid);
    connect(m_ui->hipCheckBox, &QCheckBox::toggled, this, update_valid);
    connect(m_ui->hipScriptLineEdit, &QLineEdit::textChanged, this, update_valid);
    connect(m_ui->userCertLineEdit, &QLineEdit::textChanged, this, update_valid);
    connect(m_ui->userKeyLineEdit, &QLineEdit::textChanged, this, update_valid);

    watchChangedSetting();
    update_valid();
}

GpclientWidget::~GpclientWidget()
{
    delete m_ui;
}

void GpclientWidget::setPasswordVisible(bool visible)
{
    m_ui->passwordLabel->setVisible(visible);
    m_ui->passwordField->setVisible(visible);
}

void GpclientWidget::loadSecrets(const NetworkManager::Setting::Ptr &setting)
{
    const NetworkManager::VpnSetting::Ptr vpnSetting = setting.staticCast<NetworkManager::VpnSetting>();

    if (vpnSetting) {
        m_ui->passwordField->setText(vpnSetting->secrets().value(QLatin1String("password")));
        m_ui->certPassField->setText(vpnSetting->secrets().value(QLatin1String("cert-pass")));
    }
}

void GpclientWidget::loadConfig(const NetworkManager::Setting::Ptr &setting)
{
    NetworkManager::VpnSetting::Ptr vpnSetting = setting.staticCast<NetworkManager::VpnSetting>();

    if (vpnSetting) {
        const NMStringMap data = vpnSetting->data();
        m_originalData = data;
        // toMap() always writes these, so a fresh setting() would reset them on save
        m_persistent = vpnSetting->persistent();
        m_userName = vpnSetting->username();

        // Load the portal / gateway address
        if (data.contains(QLatin1String("gateway"))) {
            m_ui->gatewayLineEdit->setText(data.value(QLatin1String("gateway")));
        }

        // The address is a gateway, not a portal
        m_ui->asGatewayCheckBox->setChecked(
            data.value(QLatin1String("as-gateway")).toLower() == QLatin1String("true"));

        // NetworkManager sets the routes and DNS (opt-in, "yes")
        // "yes" or "true" (any case), as the service reads it
        const QString nmRouting = data.value(QLatin1String("nm-routing")).toLower();
        m_ui->nmRoutingCheckBox->setChecked(nmRouting == QLatin1String("yes") || nmRouting == QLatin1String("true"));

        // Offer the gateways discovered during the last successful connection
        const QString cached = data.value(QLatin1String("gateway-list"));
        if (!cached.isEmpty()) {
            const QStringList gateways = cached.split(QLatin1Char(';'), Qt::SkipEmptyParts);
            for (const QString &gateway : gateways) {
                const QString entry = gateway.trimmed();
                if (!entry.isEmpty()) {
                    m_ui->preferredGatewayComboBox->addItem(entry);
                }
            }
        }

        const QString preferred = data.value(QLatin1String("preferred-gateway"));
        if (preferred.isEmpty()) {
            m_ui->preferredGatewayComboBox->setCurrentIndex(0);
        } else {
            const int index = m_ui->preferredGatewayComboBox->findText(preferred);
            if (index >= 0) {
                m_ui->preferredGatewayComboBox->setCurrentIndex(index);
            } else {
                // A gateway that is not in the cache yet - keep it as typed
                m_ui->preferredGatewayComboBox->setEditText(preferred);
            }
        }

        // Authentication mode (SAML is the default)
        m_ui->authModeComboBox->setCurrentIndex(
            data.value(QLatin1String("auth-mode")) == QLatin1String("credentials") ? 1 : 0);

        // Password storage: a new connection asks the agent; an existing one
        // keeps its flags (a missing key is 0, system-owned)
        m_isNew = data.isEmpty();
        const uint passwordFlags = data.value(QLatin1String("password-flags")).toUInt();
        m_passwordFlagsIndex = m_isNew || (passwordFlags & 1u) ? 0 : 1;
        if (!m_isNew && (passwordFlags & 2u)) {
            m_passwordFlagsIndex = 2;
        }
        // "Ask every time" clears and disables the field's line edit (PasswordField)
        m_ui->passwordField->setPasswordOption(passwordOptionByIndex[m_passwordFlagsIndex]);
        // The passphrase of the client certificate: the same rules
        const uint certPassFlags = data.value(QLatin1String("cert-pass-flags")).toUInt();
        m_certPassFlagsIndex = m_isNew || (certPassFlags & 1u) ? 0 : 1;
        if (!m_isNew && (certPassFlags & 2u)) {
            m_certPassFlagsIndex = 2;
        }
        m_ui->certPassField->setPasswordOption(passwordOptionByIndex[m_certPassFlagsIndex]);
        loadSecrets(setting);
        setPasswordVisible(m_ui->authModeComboBox->currentIndex() == 1);

        // Connect timeout: NetworkManager's own vpn.timeout, not a vpn.data item.
        // A profile that exists has at least the gateway in vpn.data; only a new
        // one gets the default for the authentication mode as its first value.
        // While the value is 0 (new or existing profile) it follows the
        // authentication mode until the user sets a value.
        const bool isNew = data.isEmpty();
        const uint stored = vpnSetting->timeout();
        uint timeoutValue = stored;
        m_timeoutFollowsAuthMode = (stored == 0);
        if (isNew && stored == 0) {
            timeoutValue = m_ui->authModeComboBox->currentIndex() == 0 ? samlTimeoutDefault : 0;
        }
        {
            const QSignalBlocker blocker(m_ui->timeoutSpinBox);
            m_ui->timeoutSpinBox->setValue(static_cast<double>(timeoutValue));
        }

        // Username for portals that ask for credentials on the terminal
        m_ui->usernameLineEdit->setText(data.value(QLatin1String("username")));

        // Load Browser
        const QString browserValue = data.value(QLatin1String("browser"), browserValues.first());
        const int browserIndex = m_ui->browserComboBox->findText(browserValue);
        if (browserIndex >= 0) {
            m_ui->browserComboBox->setCurrentIndex(browserIndex);
        } else {
            // An older profile with a full path - keep it as typed
            m_ui->browserComboBox->setEditText(browserValue);
        }

        const int osIndex = m_ui->osComboBox->findData(data.value(QLatin1String("os")));
        m_ui->osComboBox->setCurrentIndex(osIndex >= 0 ? osIndex : 0);

        // Load DNS
        if (data.contains(QLatin1String("dns"))) {
            m_ui->dnsLineEdit->setText(data.value(QLatin1String("dns")));
        }

        // Legacy TLS renegotiation workaround; the service switches this to
        // "Always on" itself after a connection that needed it
        const QString fixOpenssl = data.value(QLatin1String("fix-openssl")).toLower();
        if (fixOpenssl == QLatin1String("true")) {
            m_ui->fixOpensslComboBox->setCurrentIndex(1);
        } else if (fixOpenssl == QLatin1String("false")) {
            m_ui->fixOpensslComboBox->setCurrentIndex(2);
        } else {
            m_ui->fixOpensslComboBox->setCurrentIndex(0);
        }

        // Where the SAML login runs: only "dialog" selects the dialog
        m_ui->samlAuthComboBox->setCurrentIndex(data.value(QLatin1String("saml-auth")) == QLatin1String("dialog") ? 1 : 0);

        // Tunnel MTU: a missing or invalid value shows as automatic (0)
        const int mtuShown = nm_gpclient_mtu_parse(data.value(QLatin1String("mtu")).toUtf8().constData());
        m_mtuTouched = false;
        {
            const QSignalBlocker blocker(m_ui->mtuSpinBox);
            m_ui->mtuSpinBox->setValue(mtuShown > 0 ? mtuShown : 0);
        }

        // Load HIP (default: enabled)
        const QString hipValue = data.value(QLatin1String("hip"), QLatin1String("true"));
        m_ui->hipCheckBox->setChecked(hipValue.toLower() == QLatin1String("true"));

        // Load HIP script
        if (data.contains(QLatin1String("hip-script")) && !data.value(QLatin1String("hip-script")).isEmpty()) {
            m_ui->hipScriptLineEdit->setText(data.value(QLatin1String("hip-script")));
        }

        // Client certificate and key
        m_ui->userCertLineEdit->setText(data.value(QLatin1String("usercert")));
        m_ui->userKeyLineEdit->setText(data.value(QLatin1String("userkey")));
        m_ui->hipScriptLabel->setEnabled(m_ui->hipCheckBox->isChecked());
        m_ui->hipScriptLineEdit->setEnabled(m_ui->hipCheckBox->isChecked());
    }
}

QVariantMap GpclientWidget::setting() const
{
    NetworkManager::VpnSetting setting;
    setting.setServiceType(QLatin1String("org.freedesktop.NetworkManager.gpclient"));

    // Start from what the profile already had, so keys this widget does not show
    // (gateway-list written by the service, dns-domains) survive a save
    NMStringMap data = m_originalData;

    // Save the portal / gateway address
    const QString gateway = m_ui->gatewayLineEdit->text().trimmed();
    if (!gateway.isEmpty()) {
        data.insert(QLatin1String("gateway"), gateway);
    } else {
        data.remove(QLatin1String("gateway"));
    }

    // Save "address is a gateway"
    if (m_ui->asGatewayCheckBox->isChecked()) {
        data.insert(QLatin1String("as-gateway"), QLatin1String("true"));
    } else {
        data.remove(QLatin1String("as-gateway"));
    }

    // Save the preferred gateway (the automatic entry stores nothing)
    const QString preferred = m_ui->preferredGatewayComboBox->currentText().trimmed();
    if (!preferred.isEmpty() && preferred != gatewayAutoLabel()) {
        data.insert(QLatin1String("preferred-gateway"), preferred);
    } else {
        data.remove(QLatin1String("preferred-gateway"));
    }

    // Save the authentication mode (SAML is the default and stores nothing)
    if (m_ui->authModeComboBox->currentIndex() == 1) {
        data.insert(QLatin1String("auth-mode"), QLatin1String("credentials"));
    } else {
        data.remove(QLatin1String("auth-mode"));
    }

    // Save the username
    if (!m_ui->usernameLineEdit->text().isEmpty()) {
        data.insert(QLatin1String("username"), m_ui->usernameLineEdit->text());
    } else {
        data.remove(QLatin1String("username"));
    }

    // Save the password flags: a new connection gets the default, an existing
    // one keeps its own (an untouched combo writes nothing)
    const int flagsIndex = storageIndex(m_ui->passwordField);
    const uint passwordFlags = passwordFlagsByIndex[qBound(0, flagsIndex, 2)];
    if (m_isNew || flagsIndex != m_passwordFlagsIndex) {
        data.insert(QLatin1String("password-flags"), QString::number(passwordFlags));
    }

    const int certFlagsIndex = storageIndex(m_ui->certPassField);
    const uint certPassFlags = passwordFlagsByIndex[qBound(0, certFlagsIndex, 2)];
    if (m_isNew || certFlagsIndex != m_certPassFlagsIndex) {
        data.insert(QLatin1String("cert-pass-flags"), QString::number(certPassFlags));
    }

    // A one-time code is never stored. The service sets this after the first
    // code too; a new connection starts with it. The same holds for the result
    // of gpauth (secret gpauth-result) in the mode saml-auth=dialog.
    if (m_isNew && !data.contains(QLatin1String("otp-flags"))) {
        data.insert(QLatin1String("otp-flags"), QStringLiteral("2"));
    }
    if (m_isNew && !data.contains(QLatin1String("gpauth-result-flags"))) {
        data.insert(QLatin1String("gpauth-result-flags"), QStringLiteral("2"));
    }

    // Save Browser
    const QString browserText = browserValue(m_ui->browserComboBox->currentText());
    if (!browserText.isEmpty()) {
        data.insert(QLatin1String("browser"), browserText);
    } else {
        data.remove(QLatin1String("browser"));
    }

    const QString os = m_ui->osComboBox->currentData().toString();
    if (!os.isEmpty()) {
        data.insert(QLatin1String("os"), os);
    } else {
        data.remove(QLatin1String("os"));
    }

    // Save DNS
    if (!m_ui->dnsLineEdit->text().isEmpty()) {
        data.insert(QLatin1String("dns"), m_ui->dnsLineEdit->text());
    } else {
        data.remove(QLatin1String("dns"));
    }

    // Save the legacy TLS workaround. Automatic stores nothing - the service
    // reads a missing key as "auto" and switches the profile to "true" once a
    // portal needs it.
    switch (m_ui->fixOpensslComboBox->currentIndex()) {
    case 1:
        data.insert(QLatin1String("fix-openssl"), QLatin1String("true"));
        break;
    case 2:
        data.insert(QLatin1String("fix-openssl"), QLatin1String("false"));
        break;
    default:
        data.remove(QLatin1String("fix-openssl"));
        break;
    }

    // Save where the SAML login runs (the service is the default, no key)
    if (m_ui->samlAuthComboBox->currentIndex() == 1) {
        data.insert(QLatin1String("saml-auth"), QStringLiteral("dialog"));
    } else {
        data.remove(QLatin1String("saml-auth"));
    }

    // Save the MTU: 0 = automatic (no key), below 576 is saved as 576. An
    // invalid stored value shows as 0; while the user did not touch the spin box
    // the key keeps its text (data starts from m_originalData).
    const int mtu = m_ui->mtuSpinBox->value();
    const bool keepStored = !m_mtuTouched
        && nm_gpclient_mtu_parse(m_originalData.value(QLatin1String("mtu")).toUtf8().constData()) < 0;
    if (keepStored) {
        // nothing to do
    } else if (mtu <= 0) {
        data.remove(QLatin1String("mtu"));
    } else {
        data.insert(QLatin1String("mtu"), QString::number(qBound(MTU_MIN, mtu, MTU_MAX)));
    }

    // Save "NetworkManager sets the routes and DNS" (no key when off)
    if (m_ui->nmRoutingCheckBox->isChecked()) {
        data.insert(QLatin1String("nm-routing"), QLatin1String("yes"));
    } else {
        data.remove(QLatin1String("nm-routing"));
    }

    // Save HIP
    data.insert(QLatin1String("hip"),
                m_ui->hipCheckBox->isChecked() ? QLatin1String("true") : QLatin1String("false"));

    // Save HIP script (also when HIP is off: the service ignores it then)
    const QString hipScript = m_ui->hipScriptLineEdit->text().trimmed();
    if (!hipScript.isEmpty()) {
        data.insert(QLatin1String("hip-script"), hipScript);
    } else {
        data.remove(QLatin1String("hip-script"));
    }

    // Save the client certificate and key paths
    const QString userCert = m_ui->userCertLineEdit->text().trimmed();
    const QString userKey = m_ui->userKeyLineEdit->text().trimmed();
    if (!userCert.isEmpty()) {
        data.insert(QLatin1String("usercert"), userCert);
    } else {
        data.remove(QLatin1String("usercert"));
    }
    if (!userKey.isEmpty()) {
        data.insert(QLatin1String("userkey"), userKey);
    } else {
        data.remove(QLatin1String("userkey"));
    }

    setting.setData(data);

    // The password stays out of the connection when it is not to be saved. An
    // agent-owned secret goes to NetworkManager, which hands it to the agent and
    // keeps it out of the profile file.
    const QString password = m_ui->passwordField->text();
    NMStringMap secrets;
    if (!password.isEmpty() && !(passwordFlags & 2u)) {
        secrets.insert(QStringLiteral("password"), password);
    }
    // The passphrase of the key is saved only with a certificate, like the password
    const QString certPass = m_ui->certPassField->text();
    if (!userCert.isEmpty() && !certPass.isEmpty() && !(certPassFlags & 2u)) {
        secrets.insert(QStringLiteral("cert-pass"), certPass);
    }
    if (!secrets.isEmpty()) {
        setting.setSecrets(secrets);
    }
    setting.setPersistent(m_persistent);
    setting.setUsername(m_userName);

    // toMap() always writes the timeout, so leaving it out here would reset a
    // value set with nmcli (vpn.timeout) to 0 on every save
    setting.setTimeout(static_cast<uint>(m_ui->timeoutSpinBox->value()));

    return setting.toMap();
}

bool GpclientWidget::isValid() const
{
    // The same rules as the GNOME editors (nm-gpclient-validate.h): the
    // gateway must be set, the other fields must be what the service accepts
    return nm_gpclient_validate_form(m_ui->gatewayLineEdit->text().toUtf8().constData(),
                                     m_ui->usernameLineEdit->text().toUtf8().constData(),
                                     browserValue(m_ui->browserComboBox->currentText()).toUtf8().constData(),
                                     m_ui->dnsLineEdit->text().toUtf8().constData(),
                                     m_ui->hipCheckBox->isChecked(),
                                     m_ui->hipScriptLineEdit->text().toUtf8().constData(),
                                     m_ui->userCertLineEdit->text().toUtf8().constData(),
                                     m_ui->userKeyLineEdit->text().toUtf8().constData(),
                                     m_ui->osComboBox->currentData().toString().toUtf8().constData())
        == nullptr;
}
