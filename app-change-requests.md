# Application Change Requests

## 1. Mobile Layout

- Revise the formatting for phones.
- Center the option bar at the bottom of the screen on phones.
- Keep the desktop display as it is; it is already satisfactory.

## 2. Notifications and Alerts

### Doctor

- In addition to the alert, the doctor should receive an email whenever they receive an alert.
- Emails are sent to the address the doctor provides when creating their account.
- The doctor should also receive an email if a patient has not taken their blood pressure for more than 48 hours.

### Patient

- The patient should receive an alert 5 minutes before they are due to take their blood pressure.

### Settings

- It must be possible to disable this option in the settings.

## 3. Reading Validation (Maximum Threshold with Confirmation)

A confirmation must be requested immediately if either of the following is true:

1. Systolic pressure is lower than diastolic pressure.
2. Systolic pressure is greater than or equal to 210 mmHg, or diastolic pressure is greater than or equal to 150 mmHg.

In either case, regardless of the hypertension grade:

- Request a confirmation.
- Display a message explaining that the values appear to be incorrect.
- Keep requesting a confirmation until the data is valid.

## 4. Confirmation Logic

- If a confirmation gives a result that differs from the first reading, request another confirmation.
  - Example: the reading is grade 2 and the confirmation is grade 0.
- Once two readings give the same grade (initial reading and confirmation, or two confirmations):
  - determine the final grade;
  - calculate the new delay before the next reading.

## 5. Patient Settings: Analysis Tab

- Add a setting in the patient interface that removes the comparison and statistics tables from the **Analysis** tab.

## 6. Doctor Analysis Page

- Use the same layout as the patient **Analysis** page.
- Give the doctor the option to view data variation over longer periods, in addition to the standard periods (2 months, 3 months, 6 months).
- Standardize the data shown to the doctor and to the patient.

## 7. Patient Account Creation Questionnaire

- Specify that the consumption question refers to alcoholic drinks per week:
  - **English:** "How many alcoholic drinks do you have per week?"
  - **French:** « Combien de consommations alcoolisées prenez-vous par semaine ? »

## 8. Text Review

- Review the French and English text to find and correct errors.
