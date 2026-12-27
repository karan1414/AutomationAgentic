Feature: OrangeHRM login
  Scenario: Sign in with a valid test account
    Given I am on the OrangeHRM login page
    When I sign in with the configured test account
    Then I should see the Dashboard heading