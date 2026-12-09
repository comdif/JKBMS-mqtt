#!/bin/bash
#Change for your USB/RS485 device address
SERIAL_PORT="/dev/ttyUSB0"
MQTT_BROKER="127.0.0.1"
MQTT_PORT="1883"
MQTT_TOPIC="homeassistant/sensor/jk_bms/state"
INTERVALLE=2
#Change for your Battery capacity
BATCAP=314

# ==============================================================================
# CALIBRATION PARAMETERS
# ==============================================================================
ch_adjust_value=1.0728
disch_adjust_value=1000
last_valid_soc=""
# ==============================================================================

lire_bms_16bit() {
    local registre=$1
    local compte=$2
    mbpoll -m rtu -b 115200 -P none -o 2.00 -0 -t 4 \
        -r "$registre" -c "$compte" -1 -q "$SERIAL_PORT" 2>/dev/null
}

while true; do
    B_TOTAL=$(lire_bms_16bit 4608 123)
    B_TEMP=$(lire_bms_16bit 4854 4)
    B_PARAM=$(lire_bms_16bit 4096 54)

    if [ -n "$B_TOTAL" ] && [ -n "$B_TEMP" ] && [ -n "$B_PARAM" ]; then
        soc_brut=$(echo "$B_TOTAL" | awk '/^\[4691\]:/ { print $2; exit }')

        if [[ "$soc_brut" =~ ^[0-9]+$ ]] &&
           [ "$soc_brut" -ge 0 ] &&
           [ "$soc_brut" -le 100 ]; then
            last_valid_soc=$soc_brut
        fi

        if [ -n "$last_valid_soc" ]; then
            B_ALL="${B_TOTAL}"$'\n'"${B_TEMP}"$'\n'"${B_PARAM}"

            JSON_PAYLOAD=$(awk \
                -v ch_adjust_value="$ch_adjust_value" \
                -v disch_adjust_value="$disch_adjust_value" \
                -v BATCAP="$BATCAP" \
                -v final_soc="$last_valid_soc" '
            BEGIN {
                printf "{"
                c_max = 0
                c_min = 99
                idx_max = 1
                idx_min = 1
                cell_count = 0
            }

            /^[[:space:]]*\[[0-9]+\]:/ {
                clean_reg = $1
                gsub(/[\[\]:]/, "", clean_reg)
                val[clean_reg] = $2
            }

            END {
                # Voltages Cellules 1 à 16 (4608 à 4623)
                for (i = 4608; i <= 4623; i++) {
                    if (i in val) {
                        cell_idx = i - 4607
                        v_cell = val[i] / 1000
                        printf "\"cell_%02d\":%.3f,", cell_idx, v_cell
                        cell_count++

                        if (v_cell > c_max) {
                            c_max = v_cell
                            idx_max = cell_idx
                        }
                        if (v_cell < c_min) {
                            c_min = v_cell
                            idx_min = cell_idx
                        }
                    }
                }

                v_voltage = (val[4680] * 65536) + val[4681]
                v_remain = (val[4692] * 65536) + val[4693]
                v_cyc_cap = (val[4698] * 65536) + val[4699]
                
                # Current (4684-4685)
                v_current = (val[4684] * 65536) + val[4685]
                if (v_current > 2147483647) {
                    v_current -= 4294967296
                }

                if (v_current > 0) {
                    v_current *= ch_adjust_value
                } else if (v_current < 0) {
                    v_current += disch_adjust_value
                } else {
                    v_current = 0
                }

                # Power (4682-4683)
                v_power = (val[4682] * 65536) + val[4683]
                if (v_power > 2147483647) {
                    v_power -= 4294967296
                }
                if (v_power < 0) {
                    v_power = -v_power
                }

                # MOS Temperature (4686)
                v_temp_mos = val[4686]
                if (v_temp_mos > 32767) {
                    v_temp_mos -= 65536
                }
                v_temp_mos /= 10

                # ================================
                # CONFIGURATION VOLTAGE PROTECTION 
                # ================================
                v_cellovp   = val[4103] / 1000
                v_cellovpr  = val[4105] / 1000
                v_cellrcv   = val[4113] / 1000
                v_soc100v   = val[4109] / 1000
                v_celluvpr  = val[4101] / 1000
                v_soc0v     = val[4111] / 1000
                v_celluvp   = val[4099] / 1000
                v_poweroffv = val[4117] / 1000

                # ====================================
                # CONFIGURATION TEMPERATURE PROTECTION
                # ====================================
                v_charge_otp     = val[4135] / 10
                v_charge_otpr    = val[4137] / 10
                v_discharge_otp  = val[4139] / 10
                v_discharge_otpr = val[4141] / 10
                v_charge_utpr    = val[4145] / 10
                v_mos_otp        = val[4147] / 10
                v_mos_otpr       = val[4149] / 10

                # Temp Sensors (4855-4857)
                v_temp_01 = val[4855] / 10
                v_temp_02 = val[4856] / 10
                v_temp_03 = val[4857] / 10

                v_cycles = val[4697]
                v_soc = final_soc

                v_chg_en = "true"
                v_dis_en = "true"
                octet_fort = int(val[4690] / 256)

                if (octet_fort >= 240) {
                    v_bal_en = "true"
                    v_bal_cur = int(val[4690] % 256) * 10
                } else {
                    v_bal_en = "false"
                    v_bal_cur = 0
                }

                v_tot_fixed = v_voltage / 1000
                v_avg_cell = (cell_count > 0) ? (v_tot_fixed / cell_count) : 0

                printf "\"total_voltage\":%.2f,", v_tot_fixed
                printf "\"power\":%.1f,", v_power / 1000
                printf "\"current\":%.2f,", v_current / 1000
                printf "\"temp_mos\":%.1f,", v_temp_mos
                printf "\"temp_01\":%.1f,", v_temp_01
                printf "\"temp_02\":%.1f,", v_temp_02
                printf "\"temp_03\":%.1f,", v_temp_03
                printf "\"cell_avg_voltage\":%.3f,", v_avg_cell
                printf "\"balance_current\":%.3f,", v_bal_cur / 1000
                printf "\"cap_remaining\":%.2f,", v_remain / 1000
                printf "\"cycle_count\":%d,", v_cycles
                printf "\"cycle_capacity\":%.1f,", v_cyc_cap / 1000
                printf "\"soc\":%.1f,", v_soc
                printf "\"cap_nominal\":%.1f,", BATCAP
                printf "\"max_cell_voltage\":%.3f,", c_max
                printf "\"max_cell_number\":%d,", idx_max
                printf "\"min_cell_voltage\":%.3f,", c_min
                printf "\"min_cell_number\":%d,", idx_min
                printf "\"delta_cell_voltage\":%.3f,", c_max - c_min
                printf "\"balancing_enabled\":%s,", v_bal_en
                printf "\"charging_enabled\":%s,", v_chg_en
                printf "\"discharging_enabled\":%s,", v_dis_en
                
                # SETTINGS Voltage Protection MQTT Output
                printf "\"cell_OVP\":%.3f,", v_cellovp
                printf "\"cell_OVPR\":%.3f,", v_cellovpr
                printf "\"cell_RCV\":%.3f,", v_cellrcv
                printf "\"soc_100_v\":%.3f,", v_soc100v
                printf "\"cell_UVPR\":%.3f,", v_celluvpr
                printf "\"soc_0_v\":%.3f,", v_soc0v
                printf "\"cell_UVP\":%.3f,", v_celluvp
                printf "\"power_off_vol\":%.3f,", v_poweroffv
                
                # SETTINGS Temperature Protection MQTT Output
                printf "\"charge_OTP\":%.1f,", v_charge_otp
                printf "\"charge_OTPR\":%.1f,", v_charge_otpr
                printf "\"discharge_OTP\":%.1f,", v_discharge_otp
                printf "\"discharge_OTPR\":%.1f,", v_discharge_otpr
                printf "\"charge_UTPR\":%.1f,", v_charge_utpr
                printf "\"mos_OTP\":%.1f,", v_mos_otp
                printf "\"mos_OTPR\":%.1f,", v_mos_otpr
                
                printf "\"bms_status\":\"online\"}"
            }
            ' <<< "$B_ALL")

            if [ -n "$JSON_PAYLOAD" ] && [[ "$JSON_PAYLOAD" == *"total_voltage"* ]]; then
                mosquitto_pub \
                    -h "$MQTT_BROKER" \
                    -p "$MQTT_PORT" \
                    -t "$MQTT_TOPIC" \
                    -m "$JSON_PAYLOAD"
                echo "MQTT Update -> $JSON_PAYLOAD"
            fi
        fi
    fi
    sleep "$INTERVALLE"
done
