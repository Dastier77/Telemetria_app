#include <Wire.h>
#include <Adafruit_INA219.h>

Adafruit_INA219 ina219;

void setup() {
  Serial.begin(115200);
  Wire.begin(21, 22);  // SDA = GPIO21, SCL = GPIO22

  if (!ina219.begin()) {
    Serial.println("ERR_INA219");
    while (1) {
      delay(1000);
    }
  }

  ina219.setCalibration_32V_2A();
}

void loop() {
  float busVoltage_V = ina219.getBusVoltage_V();
  float shuntVoltage_mV = ina219.getShuntVoltage_mV();
  float current_mA = ina219.getCurrent_mA();

  float voltage_V = busVoltage_V + (shuntVoltage_mV / 1000.0);
  float current_A = current_mA / 1000.0;
  float power_W = voltage_V * current_A;

  if (current_A < 0.0) {
    current_A = 0.0;
    power_W = 0.0;
  }

  Serial.print(voltage_V, 2);
  Serial.print(",");
  Serial.print(current_A, 3);
  Serial.print(",");
  Serial.println(power_W, 1);

  delay(120);
}